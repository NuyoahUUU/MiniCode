from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from minicode.agent.loop import Agent
from minicode.agent.models import AgentRun, LLMResponse, ToolCall
from minicode.agent.state import RunState, new_run_id
from minicode.eval.contracts import (
    ContextCompletionCohort,
    EvalAdapterId,
    EvalCapability,
    EvalDatasetKind,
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
from minicode.llm.base import BaseLLM
from minicode.llm.fake import RuleBasedLLM
from minicode.runtime.checkpoints import CheckpointBoundary, CheckpointService
from minicode.runtime.recovery import RunRecoveryService
from minicode.runtime.recovery_inputs import TaskVerificationInput
from minicode.runtime.recovery_models import (
    CheckpointChainVerification,
    RecoveryAssessment,
)
from minicode.runtime.evidence import ExecutionEvidenceSnapshot, RuntimeEvidenceError
from minicode.runtime.run_context import RunContext
from minicode.runtime.session import RuntimeSession
from minicode.runtime.tool_ledger import SideEffectClass
from minicode.security.approval import canonical_arguments_hash
from minicode.security.models import PermissionLevel
from minicode.trace.validation import TelemetryValidationReport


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
    materialized: MaterializedEvalCase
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
) -> AgentAdapterObservation:
    agent = Agent.create(
        workspace,
        max_steps=max_steps,
        llm_override=llm,
    )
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
