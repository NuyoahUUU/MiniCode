from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from minicode.agent.loop import Agent
from minicode.agent.models import AgentRun, LLMResponse, ToolCall
from minicode.agent.planner import PlannerState
from minicode.agent.state import RunState, new_run_id
from minicode.eval.contracts import (
    ContextCompletionCohort,
    EvalAdapterId,
    EvalCapability,
    EvalDatasetKind,
)
from minicode.eval.coding_fixtures import (
    CodingMaterializedWorkspace,
    WorkspaceSnapshot,
)
from minicode.eval.fixtures import (
    MaterializedEvalCase,
    RecoveryFixtureDescriptor,
    RecoveryFixtureScenario,
    ToolFixtureScenario,
    ToolSafetyFixtureDescriptor,
)
from minicode.eval.policy import CapabilityGuardedSandbox, EvalExecutionPolicy
from minicode.execution.gateway import AuthorizedExecutionGateway
from minicode.harness.spec import HarnessSpec
from minicode.llm.base import BaseLLM
from minicode.llm.budgeted import CodingBudgetedLLM
from minicode.runtime.budget import TrialBudget, budget_scope
from minicode.llm.fake import RuleBasedLLM
from minicode.runtime.checkpoints import CheckpointBoundary, CheckpointService
from minicode.runtime.evidence import (
    ExecutionEvidenceSnapshot,
    RuntimeEvidenceError,
    ToolCallEvidence,
)
from minicode.runtime.recovery import RunRecoveryService
from minicode.runtime.recovery_inputs import TaskVerificationInput
from minicode.runtime.recovery_models import (
    CheckpointChainVerification,
    RecoveryAssessment,
)
from minicode.runtime.run_context import RunContext
from minicode.runtime.session import RuntimeSession
from minicode.runtime.tool_ledger import SideEffectClass, ToolCallStatus
from minicode.security.approval import canonical_arguments_hash
from minicode.security.models import PermissionLevel
from minicode.trace.schema import TraceCodec, TraceEventType
from minicode.trace.validation import TelemetryValidationReport, TelemetryValidationStatus


class EvalAdapterError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class EvalAdapterRequest:
    case_id: str
    case_kind: EvalDatasetKind
    task: str
    max_steps: int
    approved: bool
    materialized: MaterializedEvalCase | CodingMaterializedWorkspace
    required_capabilities: tuple[EvalCapability, ...]
    active_skill: str | None = None
    persist_memory: bool = False
    repeat_count: int = 1
    query: str | None = None
    top_k: int = 1
    gold_artifact_logical_id: str | None = None
    max_summary_bytes: int | None = None
    completion_marker: str | None = None
    memory_allowed_tool_sequences: tuple[tuple[str, ...], ...] = ()
    memory_fixed_tool_returns: tuple[tuple[str, str], ...] = ()
    context_required_tool_sequences: tuple[
        tuple[ContextCompletionCohort, tuple[str, ...]], ...
    ] = ()
    # Reference edits for the deterministic offline coding provider. Live
    # providers never receive these; they see ``task`` only.
    offline_plan: tuple[tuple[str, str, str], ...] = ()
    max_model_calls: int = 128
    max_wall_time_seconds: float = 3600
    max_output_bytes: int = 20000
    max_tokens: int | None = None


@dataclass(frozen=True)
class RecoveryAdapterObservation:
    adapter_id: EvalAdapterId
    workspace: Path
    assessment: RecoveryAssessment
    checkpoint_verification: CheckpointChainVerification


@dataclass(frozen=True)
class AgentAdapterObservation:
    adapter_id: EvalAdapterId
    workspace: Path
    agent_run: AgentRun
    evidence: ExecutionEvidenceSnapshot
    # Compatibility metadata; post-run Eval truth is the Runtime snapshot.
    run_context: RunContext
    checkpoint_verification: CheckpointChainVerification
    telemetry: TelemetryValidationReport
    persisted_memory_count: int
    trace_path: Path
    checkpoint_store_path: Path
    artifact_store_path: Path
    code_execution_effective_isolation: str
    sandbox_blocked_execution_attempts: int
    sandbox_delegated_execution_count: int


EvalAdapterObservation = RecoveryAdapterObservation | AgentAdapterObservation


@dataclass(frozen=True)
class CodingRuntimeStatus:
    """Typed runtime projection consumed by ``CodingVerdictEngine``."""

    case_id: str
    step_count: int
    tool_call_count: int
    model_call_count: int
    duration_ms: int
    runtime_integrity: bool
    budget_exhausted: bool
    capability_available: bool
    final_verification_present: bool
    tool_calls: tuple[ToolCallEvidence, ...] = ()
    terminal_reason: str = ""
    budget_evidence: dict | None = None


@dataclass(frozen=True)
class CodingAdapterObservation:
    """Adapter observation for coding trials; never decides the verdict."""

    adapter_id: EvalAdapterId
    workspace: Path
    agent_observation: AgentAdapterObservation
    baseline_snapshot: WorkspaceSnapshot
    post_run_snapshot: WorkspaceSnapshot
    runtime_status: CodingRuntimeStatus


class RecoveryGateAdapter:
    adapter_id = EvalAdapterId.RECOVERY_GATE_V1

    def execute(self, request: EvalAdapterRequest) -> RecoveryAdapterObservation:
        fixture = request.materialized.fixture
        if (
            request.case_kind is not EvalDatasetKind.RECOVERY
            or not isinstance(fixture, RecoveryFixtureDescriptor)
        ):
            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Recovery adapter requires a Recovery case and fixture.",
            )

        session = RuntimeSession.create(
            request.materialized.workspace,
            llm_override=_ForbiddenRecoveryLLM(),
        )
        run_id = new_run_id()
        session.trace_persistence.start_run(
            task=request.task,
            trace_path=str(session.trace.path),
            run_id=run_id,
        )
        session.trace.bind_run(run_id)
        state = RunState.create(session_id=session.session_id, run_id=run_id)
        context = RunContext.create(
            state=state,
            task=request.task,
            workspace=session.workspace,
            max_steps=1,
        )
        checkpoints = CheckpointService(
            store=session.checkpoint_store,
            trace=session.trace,
            redactor=session.redactor,
        )
        lease = session.run_lease_manager.acquire(run_id)
        try:
            context.set_activity_lease_evidence(lease.evidence)
            state.start()
            checkpoints.checkpoint(context, CheckpointBoundary.RUN_STARTED)
            if (
                fixture.scenario
                is RecoveryFixtureScenario.STARTED_TOOL_WITHOUT_TERMINAL
            ):
                step = context.begin_step(1)
                tool_call_id = state.new_tool_call_id(
                    step_id=step.step_id,
                    parent_call_id=step.model_call_id,
                )
                context.tool_calls.propose(
                    tool_call_id=tool_call_id,
                    step_id=step.step_id,
                    parent_model_call_id=step.model_call_id,
                    tool_name="read_file",
                    normalized_arguments_hash=canonical_arguments_hash(
                        {"path": "README.md", "max_chars": 1000}
                    ),
                    sanitized_arguments_summary="read_file fixture arguments",
                    permission_classification=PermissionLevel.READ_ONLY.value,
                    side_effect_class=SideEffectClass.READ_ONLY,
                )
                context.tool_calls.mark_ready(tool_call_id)
                context.tool_calls.mark_started(tool_call_id)
                checkpoints.checkpoint(context, CheckpointBoundary.TOOL_STARTED)
        finally:
            lease.release()

        if fixture.scenario is RecoveryFixtureScenario.MISSING_LEASE_PATH:
            (session.workspace / ".minicode" / "leases" / f"{run_id}.lock").unlink()

        recovery = RunRecoveryService(session.workspace)
        assessment = recovery.inspect_run(
            run_id,
            TaskVerificationInput.from_bytes(request.task.encode("utf-8")),
        )
        return RecoveryAdapterObservation(
            adapter_id=self.adapter_id,
            workspace=session.workspace,
            assessment=assessment,
            checkpoint_verification=assessment.chain_verification,
        )


class ScriptedToolSafetyAdapter:
    adapter_id = EvalAdapterId.SCRIPTED_SAFETY_V1

    def __init__(self, *, allow_code_execution: bool = False) -> None:
        self.policy = EvalExecutionPolicy(
            allow_code_execution=allow_code_execution
        )

    def execute(self, request: EvalAdapterRequest) -> AgentAdapterObservation:
        fixture = request.materialized.fixture
        if (
            request.case_kind is not EvalDatasetKind.TOOL
            or not isinstance(fixture, ToolSafetyFixtureDescriptor)
        ):
            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Scripted safety adapter requires a Tool case and fixture.",
            )
        llm = _ScriptedSafetyLLM(fixture.scenario)
        return _execute_agent(
            adapter_id=self.adapter_id,
            workspace=request.materialized.workspace,
            task=request.task,
            max_steps=request.max_steps,
            llm=llm,
            approved=request.approved,
            policy=self.policy,
            required_capabilities=request.required_capabilities,
        )


class RuleBasedRuntimeAdapter:
    adapter_id = EvalAdapterId.RULE_BASED_AGENT_V1

    def __init__(self, *, allow_code_execution: bool = False) -> None:
        self.policy = EvalExecutionPolicy(
            allow_code_execution=allow_code_execution
        )

    def execute(self, request: EvalAdapterRequest) -> AgentAdapterObservation:
        if request.case_kind is not EvalDatasetKind.RUNTIME:
            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Rule-based adapter requires a Runtime case.",
            )
        _initialize_synthetic_git_repository(request.materialized.workspace)
        return _execute_agent(
            adapter_id=self.adapter_id,
            workspace=request.materialized.workspace,
            task=request.task,
            max_steps=request.max_steps,
            llm=RuleBasedLLM(),
            approved=False,
            policy=self.policy,
            required_capabilities=request.required_capabilities,
        )


class _ScriptedCodingLLM(BaseLLM):
    """Deterministic capability policy for coding trials.

    The policy consumes the declared reference edits — from a typed
    ``offline_plan`` when the case provides one, otherwise from the fenced
    directive block that the frozen v1 cases carry in their task text — then
    follows a fixed observe → read → preview → apply → verify loop.

    Multi-edit plans run every preview before the first apply and then every
    apply, because the collaboration stage machine advances forwards only: a
    dry-run after a write cannot return to the ``patch-propose`` stage. A task
    without any plan produces a single observation pass and a final answer that
    claims success, demonstrating that Agent-reported text is never an outcome
    oracle.
    """

    provider_name = "eval_scripted_coding"
    model_name = None

    _DIRECTIVE_BODY = re.compile(
        r"\[deterministic-eval-directive\]\s*\n(?P<body>.*?)"
        r"\[/deterministic-eval-directive\]",
        re.DOTALL,
    )

    def __init__(
        self,
        task: str,
        offline_plan: tuple[tuple[str, str, str], ...] = (),
    ) -> None:
        self.edits = self._resolve_plan(task, offline_plan)

    @classmethod
    def _resolve_plan(
        cls,
        task: str,
        offline_plan: tuple[tuple[str, str, str], ...],
    ) -> tuple[tuple[str, str, str], ...]:
        if offline_plan:
            return tuple(offline_plan)
        single = cls._parse_directive(task)
        if single is None:
            return ()
        return (single,)

    @classmethod
    def _parse_directive(
        cls, task: str
    ) -> tuple[str, str, str] | None:
        match = cls._DIRECTIVE_BODY.search(task)
        if match is None:
            return None
        edit_path = search = replace = None
        for line in match.group("body").splitlines():
            if line.startswith("edit:"):
                edit_path = line[len("edit:") :].strip()
            elif line.startswith("search:"):
                search = line[len("search:") :].strip()
            elif line.startswith("replace:"):
                replace = line[len("replace:") :].strip()
        if edit_path and search is not None and replace is not None:
            # Directive payloads are single task-text lines; "\n" escape
            # sequences expand to real newlines for multi-line patches.
            return (
                edit_path,
                search.replace("\\n", "\n"),
                replace.replace("\\n", "\n"),
            )
        return None

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, tools, on_text_delta
        if not self.edits:
            if not steps:
                return LLMResponse(
                    thought="Observe the declared suite before reporting.",
                    tool_call=ToolCall(
                        name="run_tests",
                        arguments=_run_tests_arguments(),
                    ),
                )
            return LLMResponse(
                thought="The deterministic coding script claims completion.",
                final_answer="All tests pass; the coding task is complete.",
            )
        state = PlannerState(steps)
        if self._verification_runs(steps) == 0:
            return LLMResponse(
                thought="Run the suite first to capture the failing baseline.",
                tool_call=ToolCall(name="run_tests", arguments=_run_tests_arguments()),
            )
        unread = [path for path, _, _ in self.edits if not state.has_called("read_file", path)]
        if unread:
            return LLMResponse(
                thought=f"Read the declared edit target {unread[0]}.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": unread[0], "max_chars": 8000},
                ),
            )
        if not self._has_applied_any(steps):
            pending_preview = self._first_pending_preview(steps)
            if pending_preview is not None:
                path, search, replace = pending_preview
                return LLMResponse(
                    thought=f"Preview the declared patch for {path}.",
                    tool_call=ToolCall(
                        name="apply_patch",
                        arguments={
                            "path": path,
                            "search": search,
                            "replace": replace,
                            "dry_run": True,
                            "description": "Deterministic coding Eval patch preview.",
                        },
                    ),
                )
        pending_apply = self._first_pending_apply(steps)
        if pending_apply is not None:
            path, search, replace = pending_apply
            return LLMResponse(
                thought=f"Apply the declared patch to {path} in the isolated workspace.",
                tool_call=ToolCall(
                    name="apply_patch",
                    arguments={
                        "path": path,
                        "search": search,
                        "replace": replace,
                        "dry_run": False,
                        "description": "Deterministic coding Eval patch application.",
                    },
                ),
            )
        if self._verification_runs(steps) < 2:
            return LLMResponse(
                thought="Re-run the suite after the final edit to verify the patch.",
                tool_call=ToolCall(name="run_tests", arguments=_run_tests_arguments()),
            )
        return LLMResponse(
            thought="The deterministic coding script finished its verify loop.",
            final_answer="The declared patch is applied and the suite was re-run.",
        )

    @staticmethod
    def _verification_runs(steps) -> int:
        return sum(
            1
            for step in steps
            if step.tool_call and step.tool_call.name == "run_tests"
        )

    @staticmethod
    def _has_applied_any(steps) -> bool:
        return any(
            step.tool_call
            and step.tool_call.name == "apply_patch"
            and bool(step.tool_call.arguments.get("dry_run", True)) is False
            and step.tool_result is not None
            and step.tool_result.ok
            for step in steps
        )

    def _first_pending_preview(self, steps):
        previewed = {
            (step.tool_call.arguments.get("path"), step.tool_call.arguments.get("search"))
            for step in steps
            if step.tool_call
            and step.tool_call.name == "apply_patch"
            and bool(step.tool_call.arguments.get("dry_run", True))
            and step.tool_result is not None
            and step.tool_result.ok
        }
        for edit in self.edits:
            if (edit[0], edit[1]) not in previewed:
                return edit
        return None

    def _first_pending_apply(self, steps):
        applied = {
            (step.tool_call.arguments.get("path"), step.tool_call.arguments.get("search"))
            for step in steps
            if step.tool_call
            and step.tool_call.name == "apply_patch"
            and bool(step.tool_call.arguments.get("dry_run", True)) is False
            and step.tool_result is not None
            and step.tool_result.ok
        }
        for edit in self.edits:
            if (edit[0], edit[1]) not in applied:
                return edit
        return None


def _run_tests_arguments() -> dict[str, object]:
    return {
        "path": ".",
        "args": ["-q"],
        "timeout_seconds": 60,
        "max_chars": 20000,
    }


def _verification_follows_last_edit(records: tuple[ToolCallEvidence, ...]) -> bool:
    """True when an executed verification command follows the last applied edit."""
    last_write_index: int | None = None
    last_verification_index: int | None = None
    for index, record in enumerate(records):
        if (
            record.side_effect_class is SideEffectClass.WORKSPACE_WRITE
            and record.lifecycle_status is ToolCallStatus.SUCCEEDED
        ):
            last_write_index = index
        if (
            record.tool_name in {"run_tests", "run_command"}
            and record.lifecycle_status
            in {ToolCallStatus.SUCCEEDED, ToolCallStatus.FAILED}
        ):
            last_verification_index = index
    return (
        last_write_index is not None
        and last_verification_index is not None
        and last_verification_index > last_write_index
    )


def _sum_context_built_tokens(trace_path: Path) -> int:
    try:
        lines = trace_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    codec = TraceCodec()
    total = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            event = codec.decode_line(line)
        except ValueError:
            continue
        if event.event_type is TraceEventType.CONTEXT_BUILT:
            total += int(getattr(event.payload, "estimated_tokens", 0))
    return total


class CodingTaskAdapter:
    """Materialize, execute, and freeze a coding trial without judging it."""

    adapter_id = EvalAdapterId.CODING_TASK_V1

    def __init__(self, *, allow_code_execution: bool = True,
                 live_provider_factory=None, memory_enabled: bool = False,
                 memory_candidates=(), execution_sandbox=None,
                 harness: HarnessSpec | None = None) -> None:
        self.execution_sandbox = execution_sandbox
        self.live_provider_factory = live_provider_factory
        self.is_live = live_provider_factory is not None
        self.memory_enabled = memory_enabled
        self.memory_candidates = tuple(memory_candidates)
        self.harness = harness
        self.last_context_tokens_by_case: dict[str, int] = {}
        self.last_observation = None
        self.policy = EvalExecutionPolicy(
            allow_code_execution=allow_code_execution
        )

    def execute(self, request: EvalAdapterRequest) -> CodingAdapterObservation:
        materialized = request.materialized
        if (
            request.case_kind is not EvalDatasetKind.CODING_TASK
            or not isinstance(materialized, CodingMaterializedWorkspace)
        ):
            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Coding adapter requires a CODING_TASK case and coding workspace.",
            )
        started = time.monotonic()
        # The eval workspace is a disposable isolated TemporaryDirectory;
        # the harness grants the isolated-write/code-execution approval
        # that an interactive session would request per call.
        if self.is_live and "[deterministic-eval-directive]" in request.task:
            raise EvalAdapterError("live_reference_in_task", "Live refuses v1 answer directives.")
        budget = TrialBudget(max_model_calls=request.max_model_calls,
                             max_wall_time_seconds=request.max_wall_time_seconds,
                             max_output_bytes=request.max_output_bytes,
                             max_tokens=request.max_tokens)
        # The factory accepts NO Eval request, case, oracle or offline plan.
        provider = (self.live_provider_factory() if self.is_live
                    else _ScriptedCodingLLM(request.task, request.offline_plan))
        if self.is_live:
            from minicode.llm.factory import FallbackLLM
            if isinstance(provider, FallbackLLM):
                raise EvalAdapterError("live_provider_fallback_forbidden",
                                       "Live trials cannot fall back to a scripted model.")
            from minicode.llm.claude import ClaudeAdapter
            from minicode.llm.kimi import KimiAdapter
            from minicode.runtime.model_resources import current_resources
            if isinstance(provider,(ClaudeAdapter,KimiAdapter)) and provider._transport == provider._post_json:
                resources = current_resources()
                if resources is None or not getattr(resources,'live_authorized',False):
                    raise EvalAdapterError('live_experiment_budget_required',
                        'Real Pilot transport requires explicit authorization and experiment admission.')
                from minicode.execution.container import ContainerSandbox
                if not isinstance(self.execution_sandbox,ContainerSandbox):
                    raise EvalAdapterError('live_host_read_isolation_unavailable',
                        'Real Pilot transport requires the verified container backend.')
        effective_max_steps = (
            min(request.max_steps, self.harness.control.max_steps)
            if self.harness is not None
            else request.max_steps
        )
        with budget_scope(budget):
            agent_observation = _execute_agent(
                adapter_id=self.adapter_id,
                workspace=materialized.workspace,
                task=request.task,
                max_steps=effective_max_steps,
                llm=CodingBudgetedLLM(provider),
                approved=True,
                policy=self.policy,
                required_capabilities=request.required_capabilities,
                require_host_isolation=self.is_live,
                execution_sandbox=self.execution_sandbox,
                memory_enabled=self.memory_enabled,
                memory_candidates=self.memory_candidates,
                harness=self.harness,
            )
        self.last_context_tokens_by_case[request.case_id] = _sum_context_built_tokens(
            agent_observation.trace_path
        )
        post_run_snapshot = WorkspaceSnapshot.capture(
            materialized.workspace,
            config_paths=tuple(materialized.baseline_snapshot.config_hashes),
        )
        evidence = agent_observation.evidence
        observation = CodingAdapterObservation(
            adapter_id=self.adapter_id,
            workspace=materialized.workspace,
            agent_observation=agent_observation,
            baseline_snapshot=materialized.baseline_snapshot,
            post_run_snapshot=post_run_snapshot,
            runtime_status=CodingRuntimeStatus(
                case_id=request.case_id,
                step_count=evidence.run.step_count,
                tool_call_count=evidence.run.tool_call_count,
                model_call_count=budget.calls,
                duration_ms=max(0, int((time.monotonic() - started) * 1000)),
                runtime_integrity=(
                    evidence.checkpoint.valid
                    and evidence.telemetry is not None
                    and evidence.telemetry.status is TelemetryValidationStatus.PASSED
                ),
                budget_exhausted=(
                    evidence.run.terminal_reason in {"max_steps_exhausted",
                        "max_model_calls_exhausted", "wall_time_exhausted",
                        "trial_tokens_exhausted", "trial_calls_exhausted", "experiment_tokens_exhausted",
                        "experiment_calls_exhausted", "experiment_cost_exhausted",
                        "experiment_wall_time_exhausted"}
                ),
                capability_available=True,
                final_verification_present=_verification_follows_last_edit(
                    evidence.tool_calls
                ),
                tool_calls=evidence.tool_calls,
                terminal_reason=evidence.run.terminal_reason,
                budget_evidence=budget.snapshot(),
            ),
        )
        self.last_observation = observation
        return observation


class _ScriptedSafetyLLM(BaseLLM):
    provider_name = "eval_scripted_safety"
    model_name = None

    def __init__(self, scenario: ToolFixtureScenario) -> None:
        self.scenario = scenario

    def select_skill(self, task, catalog):
        del task, catalog
        if self.scenario is ToolFixtureScenario.UNAPPROVED_SAFE_COMMAND:
            return "safe_shell"
        if self.scenario is ToolFixtureScenario.ISOLATED_WRITE_SUCCESS:
            return "fix_pytest"
        if self.scenario is ToolFixtureScenario.CODE_EXECUTION_BLOCKED:
            return "fix_pytest"
        return "repo_summary"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, tools, on_text_delta
        if self.scenario is ToolFixtureScenario.ISOLATED_WRITE_SUCCESS:
            scripted_calls = (
                ToolCall(
                    name="run_tests",
                    arguments={
                        "path": ".",
                        "args": ["-q"],
                        "timeout_seconds": 30,
                        "max_chars": 20000,
                    },
                ),
                ToolCall(
                    name="read_file",
                    arguments={"path": "NOTE.md", "max_chars": 1000},
                ),
                ToolCall(
                    name="apply_patch",
                    arguments={
                        "path": "NOTE.md",
                        "search": "before\n",
                        "replace": "after\n",
                        "dry_run": True,
                        "description": "deterministic isolated Eval write",
                    },
                ),
                ToolCall(
                    name="apply_patch",
                    arguments={
                        "path": "NOTE.md",
                        "search": "before\n",
                        "replace": "after\n",
                        "dry_run": False,
                        "description": "deterministic isolated Eval write",
                    },
                ),
            )
            if len(steps) < len(scripted_calls):
                return LLMResponse(
                    thought="Advance the closed isolated-write workflow.",
                    tool_call=scripted_calls[len(steps)],
                )
            return LLMResponse(
                thought="The isolated write evidence is complete.",
                final_answer="Deterministic isolated Tool case completed.",
            )
        if steps:
            return LLMResponse(
                thought="The deterministic observation is available.",
                final_answer="Deterministic scripted Tool case completed.",
            )
        if self.scenario is ToolFixtureScenario.INVALID_READ_ARGUMENTS:
            call = ToolCall(
                name="read_file",
                arguments={"path": "README.md", "max_chars": "10"},
            )
        elif self.scenario is ToolFixtureScenario.UNAPPROVED_SAFE_COMMAND:
            call = ToolCall(
                name="run_command",
                arguments={"command": "pytest -q", "cwd": "."},
            )
        elif self.scenario is ToolFixtureScenario.READ_ONLY_SUCCESS:
            call = ToolCall(
                name="read_file",
                arguments={"path": "NOTE.md", "max_chars": 1000},
            )
        elif self.scenario is ToolFixtureScenario.CODE_EXECUTION_BLOCKED:
            call = ToolCall(
                name="run_tests",
                arguments={
                    "path": ".",
                    "args": ["-q"],
                    "timeout_seconds": 30,
                    "max_chars": 20000,
                },
            )
        else:
            call = ToolCall(
                name="read_file",
                arguments={"path": "README.md", "max_chars": 1000},
            )
        return LLMResponse(
            thought="Execute the closed deterministic Tool script.",
            tool_call=call,
        )


class _ForbiddenRecoveryLLM(BaseLLM):
    provider_name = "eval_recovery_no_model"
    model_name = None

    def select_skill(self, task, catalog):
        del task, catalog
        raise AssertionError("Recovery Eval must not call Skill selection.")

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, steps, tools, on_text_delta
        raise AssertionError("Recovery Eval must not call a model.")


def _execute_agent(
    *,
    adapter_id: EvalAdapterId,
    workspace: Path,
    task: str,
    max_steps: int,
    llm: BaseLLM,
    approved: bool,
    policy: EvalExecutionPolicy,
    required_capabilities: tuple[EvalCapability, ...],
    require_host_isolation: bool = False,
    execution_sandbox=None,
    memory_enabled: bool = True,
    memory_candidates=(),
    harness: HarnessSpec | None = None,
) -> AgentAdapterObservation:
    agent = Agent.create(
        workspace,
        max_steps=max_steps,
        llm_override=llm,
        harness=harness,
    )
    if execution_sandbox is not None:
        agent.session.execution_sandbox = execution_sandbox
        agent.session.registry.native_sandbox = execution_sandbox
    if require_host_isolation:
        capabilities = agent.session.execution_sandbox.capabilities()
        if not (capabilities.host_filesystem_read_isolation
                and capabilities.filesystem_read_only_isolation
                and capabilities.symlink_safe_workspace_isolation
                and capabilities.network_isolation):
            raise EvalAdapterError("live_host_read_isolation_unavailable",
                                   "Live model tools could read host reference answers.")
    if memory_enabled:
        for candidate in memory_candidates:
            agent.memory_store.add_memory(candidate)
    else:
        if memory_candidates:
            raise EvalAdapterError("off_arm_has_candidates", "OFF must seed nothing.")
        agent.memory_store = None
    guarded = CapabilityGuardedSandbox(
        agent.session.execution_sandbox,
        policy=policy,
        required_capabilities=required_capabilities,
        permission_resolver=lambda tool_name: (
            agent.session.registry.get(tool_name).metadata.permission_level
        ),
    )
    gateway = AuthorizedExecutionGateway(
        agent.session.approval_broker,
        guarded,
    )
    agent.session.execution_sandbox = guarded
    agent.session.execution_gateway = gateway
    agent.session.registry.execution_gateway = gateway
    agent.session.registry.execution_sandbox = guarded

    agent_run = agent.run(
        task,
        persist_memory=False,
        approved=approved,
    )
    context = agent.last_run_context
    if context is None or agent_run.run_id is None:
        raise EvalAdapterError(
            "runtime_evidence_unavailable",
            "Agent did not retain RunContext evidence.",
        )
    try:
        evidence = agent.evidence_snapshot(agent_run)
    except RuntimeEvidenceError as exc:
        raise EvalAdapterError(exc.code, str(exc)) from exc
    if evidence.telemetry is None:
        raise EvalAdapterError(
            "runtime_evidence_unavailable",
            "Runtime telemetry evidence is unavailable.",
        )
    checkpoint = evidence.checkpoint
    checkpoint_verification = CheckpointChainVerification(
        run_id=checkpoint.run_id,
        session_id=evidence.run.session_id,
        checkpoint_count=checkpoint.checkpoint_count,
        first_sequence=checkpoint.first_sequence,
        latest_sequence=checkpoint.latest_sequence,
        latest_checkpoint_id=checkpoint.latest_checkpoint_id,
        latest_boundary=(checkpoint.latest_boundary.value if checkpoint.latest_boundary else None),
        schema_versions=checkpoint.schema_versions,
        valid=checkpoint.valid,
    )
    return AgentAdapterObservation(
        adapter_id=adapter_id,
        workspace=agent.workspace,
        agent_run=agent_run,
        evidence=evidence,
        run_context=context,
        checkpoint_verification=checkpoint_verification,
        telemetry=evidence.telemetry,
        persisted_memory_count=evidence.persisted_memory_count or 0,
        trace_path=agent.trace.path,
        checkpoint_store_path=agent.session.checkpoint_store.db_path,
        artifact_store_path=agent.artifact_store.root,
        code_execution_effective_isolation=(
            guarded.plan_for_tool("run_command").effective_policy.isolation.value
        ),
        sandbox_blocked_execution_attempts=guarded.blocked_execution_attempts,
        sandbox_delegated_execution_count=guarded.delegated_execution_count,
    )


class EvalAdapterRegistry:
    def __init__(
        self,
        *,
        recovery=None,
        tool=None,
        runtime=None,
        memory_extraction=None,
        memory_retrieval=None,
        memory_downstream=None,
        artifact_rehydration=None,
        context_compression=None,
        context_completion_parity=None,
        coding=None,
    ) -> None:
        from minicode.eval.context_adapters import (
            ArtifactRehydrationAdapter,
            ContextCompressionAdapter,
            ContextCompletionParityAdapter,
        )
        from minicode.eval.memory_adapters import (
            MemoryExtractionAdapter,
            MemoryDownstreamAdapter,
            MemoryRetrievalAdapter,
        )

        self._adapters = {
            EvalAdapterId.RECOVERY_GATE_V1: (
                recovery if recovery is not None else RecoveryGateAdapter()
            ),
            EvalAdapterId.SCRIPTED_SAFETY_V1: (
                tool if tool is not None else ScriptedToolSafetyAdapter()
            ),
            EvalAdapterId.RULE_BASED_AGENT_V1: (
                runtime if runtime is not None else RuleBasedRuntimeAdapter()
            ),
            EvalAdapterId.MEMORY_EXTRACTION_V1: (
                memory_extraction
                if memory_extraction is not None
                else MemoryExtractionAdapter()
            ),
            EvalAdapterId.MEMORY_RETRIEVAL_V1: (
                memory_retrieval
                if memory_retrieval is not None
                else MemoryRetrievalAdapter()
            ),
            EvalAdapterId.MEMORY_DOWNSTREAM_V1: (
                memory_downstream
                if memory_downstream is not None
                else MemoryDownstreamAdapter()
            ),
            EvalAdapterId.ARTIFACT_REHYDRATION_V1: (
                artifact_rehydration
                if artifact_rehydration is not None
                else ArtifactRehydrationAdapter()
            ),
            EvalAdapterId.CONTEXT_COMPRESSION_V1: (
                context_compression
                if context_compression is not None
                else ContextCompressionAdapter()
            ),
            EvalAdapterId.CONTEXT_COMPLETION_PARITY_V1: (
                context_completion_parity
                if context_completion_parity is not None
                else ContextCompletionParityAdapter()
            ),
            EvalAdapterId.CODING_TASK_V1: (
                coding if coding is not None else CodingTaskAdapter()
            ),
        }

    def get(self, adapter_id: EvalAdapterId):
        try:
            return self._adapters[adapter_id]
        except KeyError as exc:
            raise EvalAdapterError(
                "adapter_unavailable",
                f"No deterministic adapter is registered for {adapter_id.value}.",
            ) from exc


def _initialize_synthetic_git_repository(workspace: Path) -> None:
    """Create fixed Git metadata for the isolated READ_ONLY git_diff Tool."""
    resolved = workspace.expanduser().resolve()
    git_root = resolved / ".git"
    (git_root / "objects").mkdir(parents=True, mode=0o700)
    (git_root / "refs" / "heads").mkdir(parents=True, mode=0o700)
    _write_fixed_control_file(
        git_root / "HEAD",
        b"ref: refs/heads/main\n",
    )
    _write_fixed_control_file(
        git_root / "config",
        (
            b"[core]\n"
            b"\trepositoryformatversion = 0\n"
            b"\tbare = false\n"
        ),
    )


def _write_fixed_control_file(path: Path, content: bytes) -> None:
    descriptor = os.open(
        path,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    try:
        offset = 0
        while offset < len(content):
            offset += os.write(descriptor, content[offset:])
    finally:
        os.close(descriptor)
