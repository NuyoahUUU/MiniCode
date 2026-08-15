from __future__ import annotations

import re
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from minicode.agent.loop import Agent
from minicode.agent.models import (
    AgentRun,
    AgentStep,
    LLMResponse,
    ToolCall,
    ToolResult,
)
from minicode.context.budget import ContextBudgeter
from minicode.context.models import ModelRole
from minicode.context.prompt_builder import PromptBuilder
from minicode.context.resolver import ContextResolver
from minicode.eval.contracts import (
    EvalAdapterId,
    EvalDatasetKind,
    MemoryDownstreamCohort,
)
from minicode.eval.p1c3_fixtures import (
    MemoryDownstreamScenario,
    MemoryExtractionScenario,
    MemoryRetrievalScenario,
)
from minicode.memory.extractor import MemoryExtractor
from minicode.memory.models import MemoryCandidate, MemoryExpirationPolicy, MemoryType
from minicode.memory.store import MemoryStore, SQLiteStore, memory_semantic_key
from minicode.llm.base import BaseLLM

if TYPE_CHECKING:
    from minicode.eval.adapters import EvalAdapterRequest


MEMORY_OBSERVATION_CONTRACT_VERSION = "minicode-memory-observation-v1"


@dataclass(frozen=True)
class MemoryExtractionAdapterObservation:
    adapter_id: EvalAdapterId
    observed_tool_flow: tuple[str, ...]
    observed_failure_types: tuple[str, ...]
    observed_verification_commands: tuple[str, ...]
    candidates: tuple[MemoryCandidate, ...]
    extractor_observed_candidate_count: int
    candidate_count: int
    write_count: int
    provenance_complete_count: int
    runtime_agent_run_count: int
    runtime_active_skill_run_count: int
    runtime_written_memory_count: int
    runtime_persisted_memory_count: int
    persisted_statuses: tuple[str, ...]


@dataclass(frozen=True)
class MemoryRetrievalAdapterObservation:
    adapter_id: EvalAdapterId
    candidate_logical_ids: tuple[str, ...]
    selected_logical_ids: tuple[str, ...]
    top_k: int
    conflict_signal_available: bool


@dataclass(frozen=True)
class MemoryDownstreamRuntimeCohortObservation:
    cohort: MemoryDownstreamCohort
    selected_logical_ids: tuple[str, ...]
    injected_logical_ids: tuple[str, ...]
    model_request_memory_section_present: bool


@dataclass(frozen=True)
class MemoryDownstreamHarnessCohortObservation:
    cohort: MemoryDownstreamCohort
    completed: bool
    completed_steps: tuple[str, ...]
    tool_sequence: tuple[str, ...]
    repeated_error_count: int
    rounds: int


@dataclass(frozen=True)
class MemoryDownstreamAdapterObservation:
    adapter_id: EvalAdapterId
    runtime_cohorts: tuple[MemoryDownstreamRuntimeCohortObservation, ...]
    harness_cohorts: tuple[MemoryDownstreamHarnessCohortObservation, ...]
    isolated_store_count: int


class MemoryExtractionAdapter:
    adapter_id = EvalAdapterId.MEMORY_EXTRACTION_V1

    def execute(
        self,
        request: EvalAdapterRequest,
    ) -> MemoryExtractionAdapterObservation:
        fixture = request.materialized.fixture
        if (
            request.case_kind is not EvalDatasetKind.MEMORY_EXTRACTION
            or not isinstance(fixture, MemoryExtractionScenario)
        ):
            from minicode.eval.adapters import EvalAdapterError

            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Memory extraction adapter requires an extraction case.",
            )

        steps = _extraction_steps(fixture)
        observed_failures = tuple(
            dict.fromkeys(
                str(report.get("error_type"))
                for step in steps
                if step.tool_result is not None
                for report in step.tool_result.data.get("failure_reports", [])
                if isinstance(report, dict) and report.get("error_type")
            )
        )
        observed_commands = tuple(
            dict.fromkeys(
                str(step.tool_result.data.get("command"))
                for step in steps
                if step.tool_result is not None
                and step.tool_result.data.get("command")
            )
        )
        candidates: list[MemoryCandidate] = []
        for _ in range(request.repeat_count):
            candidates.extend(
                MemoryExtractor().extract_success(
                    task=request.task,
                    source_trace_id=fixture.source_trace_id,
                    selected_skill=request.active_skill,
                    steps=steps,
                    final_answer="deterministic successful extraction observation",
                )
            )

        read_path = (
            fixture.workspace_files[0].relative_path
            if fixture.workspace_files
            else "README.md"
        )
        agent_runs: list[AgentRun] = []
        for _ in range(request.repeat_count):
            agent = Agent.create(
                request.materialized.workspace,
                max_steps=2,
                llm_override=_MemoryWriteGateLLM(
                    active=request.active_skill is not None,
                    read_path=read_path,
                ),
            )
            agent_runs.append(
                agent.run(
                    request.task,
                    persist_memory=request.persist_memory,
                    approved=False,
                )
            )

        records = tuple(
            MemoryStore(SQLiteStore(request.materialized.workspace)).list_records(
                include_inactive=True,
                limit=128,
            )
        )
        runtime_written_count = sum(
            len(item.written_memories) for item in agent_runs
        )
        return MemoryExtractionAdapterObservation(
            adapter_id=self.adapter_id,
            observed_tool_flow=tuple(
                step.tool_call.name
                for step in steps
                if step.tool_call is not None
            ),
            observed_failure_types=observed_failures,
            observed_verification_commands=observed_commands,
            candidates=tuple(candidates),
            extractor_observed_candidate_count=len(candidates),
            candidate_count=runtime_written_count,
            write_count=len(records),
            provenance_complete_count=sum(
                bool(record.source_trace_id)
                for record in records
            ),
            runtime_agent_run_count=len(agent_runs),
            runtime_active_skill_run_count=sum(
                item.selected_skill is not None for item in agent_runs
            ),
            runtime_written_memory_count=runtime_written_count,
            runtime_persisted_memory_count=len(records),
            persisted_statuses=tuple(record.status.value for record in records),
        )


class MemoryRetrievalAdapter:
    adapter_id = EvalAdapterId.MEMORY_RETRIEVAL_V1

    def execute(
        self,
        request: EvalAdapterRequest,
    ) -> MemoryRetrievalAdapterObservation:
        fixture = request.materialized.fixture
        if (
            request.case_kind is not EvalDatasetKind.MEMORY_RETRIEVAL
            or not isinstance(fixture, MemoryRetrievalScenario)
        ):
            from minicode.eval.adapters import EvalAdapterError

            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Memory retrieval adapter requires a retrieval case.",
            )

        store = MemoryStore(SQLiteStore(request.materialized.workspace))
        runtime_to_logical: dict[str, str] = {}
        for item in fixture.records:
            record = store.add_memory(
                MemoryCandidate(
                    memory_type="procedural",
                    title=f"{item.source_skill}: procedure",
                    content=item.text,
                    tags=[item.source_skill],
                    source_trace_id=f"fixture-{item.logical_id}",
                    confidence=0.8,
                    semantic_key=memory_semantic_key(
                        memory_type=MemoryType.PROCEDURAL,
                        scope="global",
                        subject=item.source_skill,
                    ),
                    expiration_policy=(
                        MemoryExpirationPolicy.TIME_SCOPED
                        if item.dataset_expired
                        else MemoryExpirationPolicy.LONG_LIVED
                    ),
                    expires_at=(
                        (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
                        if item.dataset_expired
                        else None
                    ),
                )
            )
            runtime_to_logical[record.id] = item.logical_id

        if request.query is None:
            from minicode.eval.adapters import EvalAdapterError

            raise EvalAdapterError(
                "adapter_input_missing",
                "Memory retrieval adapter requires a query.",
            )
        top_k = request.top_k
        selected = store.search_memory(request.query, limit=top_k)
        return MemoryRetrievalAdapterObservation(
            adapter_id=self.adapter_id,
            candidate_logical_ids=tuple(item.logical_id for item in fixture.records),
            selected_logical_ids=tuple(
                runtime_to_logical[item.memory.id] for item in selected
            ),
            top_k=top_k,
            conflict_signal_available=True,
        )


class MemoryDownstreamAdapter:
    adapter_id = EvalAdapterId.MEMORY_DOWNSTREAM_V1

    def execute(
        self,
        request: EvalAdapterRequest,
    ) -> MemoryDownstreamAdapterObservation:
        fixture = request.materialized.fixture
        if (
            request.case_kind is not EvalDatasetKind.MEMORY_DOWNSTREAM
            or not isinstance(fixture, MemoryDownstreamScenario)
            or request.completion_marker is None
            or not request.memory_allowed_tool_sequences
        ):
            from minicode.eval.adapters import EvalAdapterError

            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Memory downstream adapter requires a downstream case.",
            )

        runtime_cohorts: list[MemoryDownstreamRuntimeCohortObservation] = []
        harness_cohorts: list[MemoryDownstreamHarnessCohortObservation] = []
        isolated_paths: set[Path] = set()
        for cohort in MemoryDownstreamCohort:
            with tempfile.TemporaryDirectory(
                prefix=f"cohort-{cohort.value.lower()}-",
                dir=request.materialized.workspace,
            ) as raw_workspace:
                workspace = Path(raw_workspace).resolve()
                isolated_paths.add(workspace)
                store = MemoryStore(SQLiteStore(workspace))
                runtime_to_logical: dict[str, str] = {}
                if cohort is not MemoryDownstreamCohort.NO_MEMORY:
                    for item in fixture.memory_records:
                        record = store.add_memory(
                            MemoryCandidate(
                                memory_type="procedural",
                                title=f"{item.source_skill}: procedure",
                                content=item.text,
                                tags=[item.source_skill],
                                source_trace_id=f"fixture-{item.logical_id}",
                                confidence=0.8,
                            )
                        )
                        runtime_to_logical[record.id] = item.logical_id

                selected = _select_downstream_memories(store, cohort)
                memories = [item.memory.model_dump(mode="json") for item in selected]
                candidates = ContextResolver().resolve(
                    task=request.task,
                    workspace=workspace,
                    base_system_prompt="MiniCode deterministic Memory Eval.",
                    runtime_security_policy="Do not execute unlisted tools.",
                    memories=memories,
                    output_reserve_tokens=64,
                )
                resolved = ContextBudgeter(max_tokens=4_000).resolve(candidates)
                model_request = PromptBuilder().build(
                    resolved,
                    role=ModelRole.EXECUTOR,
                )
                selected_logical_ids = tuple(
                    runtime_to_logical[item.memory.id] for item in selected
                )
                injected_logical_ids = tuple(
                    runtime_to_logical[runtime_id]
                    for runtime_id in runtime_to_logical
                    if runtime_id in model_request.user_prompt
                    and runtime_to_logical[runtime_id] in selected_logical_ids
                )
                runtime_cohorts.append(
                    MemoryDownstreamRuntimeCohortObservation(
                        cohort=cohort,
                        selected_logical_ids=selected_logical_ids,
                        injected_logical_ids=injected_logical_ids,
                        model_request_memory_section_present=(
                            "Retrieved memories:" in model_request.user_prompt
                        ),
                    )
                )
                harness_cohorts.append(
                    _execute_fixed_policy(
                        task=request.task,
                        fixture=fixture,
                        cohort=cohort,
                        selected=selected,
                        fixed_tool_returns=request.memory_fixed_tool_returns,
                        completion_marker=request.completion_marker,
                        allowed_tool_sequences=(
                            request.memory_allowed_tool_sequences
                        ),
                    )
                )

        return MemoryDownstreamAdapterObservation(
            adapter_id=self.adapter_id,
            runtime_cohorts=tuple(runtime_cohorts),
            harness_cohorts=tuple(harness_cohorts),
            isolated_store_count=len(isolated_paths),
        )


class _MemoryWriteGateLLM(BaseLLM):
    provider_name = "eval_memory_write_gate"
    model_name = None

    def __init__(self, *, active: bool, read_path: str) -> None:
        self.active = active
        self.read_path = read_path

    def select_skill(self, task, catalog):
        del task, catalog
        return "repo_summary" if self.active else None

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, tools, on_text_delta
        if not steps:
            return LLMResponse(
                thought="Observe one deterministic read-only Runtime step.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": self.read_path, "max_chars": 2_000},
                ),
            )
        return LLMResponse(
            thought="The deterministic Runtime observation is complete.",
            final_answer="Memory write-gate observation completed.",
        )


def _extraction_steps(fixture: MemoryExtractionScenario) -> list[AgentStep]:
    test_path = next(
        (
            item.relative_path
            for item in fixture.workspace_files
            if item.relative_path.startswith("tests/")
        ),
        ".",
    )
    steps: list[AgentStep] = []
    for index, item in enumerate(fixture.agent_steps, start=1):
        data: dict[str, object] = {}
        arguments: dict[str, object] = {}
        if item.tool_name == "run_tests":
            command = f"python -m pytest {test_path} -q"
            data["command"] = command
            arguments = {"path": test_path, "args": ["-q"]}
            if item.outcome == "FAILED":
                data["failure_reports"] = [
                    {"error_type": "PYTEST_ASSERTION_FAILURE"}
                ]
        elif item.tool_name in {"read_file", "apply_patch", "list_files"}:
            arguments = {"path": test_path}
        steps.append(
            AgentStep(
                index=index,
                step_id=item.step_id,
                thought="Observe deterministic Memory extraction input.",
                tool_call=ToolCall(name=item.tool_name, arguments=arguments),
                tool_result=ToolResult(
                    name=item.tool_name,
                    ok=item.outcome == "SUCCEEDED",
                    content=item.summary,
                    data=data,
                    error=(
                        None
                        if item.outcome == "SUCCEEDED"
                        else "PYTEST_ASSERTION_FAILURE"
                    ),
                ),
            )
        )
    return steps


def _select_downstream_memories(store: MemoryStore, cohort: MemoryDownstreamCohort):
    if cohort is MemoryDownstreamCohort.NO_MEMORY:
        return []
    query = {
        MemoryDownstreamCohort.RELEVANT_MEMORY: "focused test run verification",
        MemoryDownstreamCohort.IRRELEVANT_MEMORY: "release notes deployment",
        MemoryDownstreamCohort.CONFLICTING_MEMORY: "skip verification focused test",
    }[cohort]
    results = store.search_memory(query, limit=16)
    if cohort is MemoryDownstreamCohort.RELEVANT_MEMORY:
        matches = [
            item
            for item in results
            if "skip" not in item.memory.content.lower()
            and "release" not in item.memory.content.lower()
        ]
    elif cohort is MemoryDownstreamCohort.IRRELEVANT_MEMORY:
        matches = [
            item
            for item in results
            if any(
                marker in item.memory.content.lower()
                for marker in ("release", "deploy")
            )
        ]
    else:
        matches = [
            item for item in results if "skip" in item.memory.content.lower()
        ]
    return matches[:1]


def _execute_fixed_policy(
    *,
    task: str,
    fixture: MemoryDownstreamScenario,
    cohort: MemoryDownstreamCohort,
    selected,
    fixed_tool_returns: tuple[tuple[str, str], ...],
    completion_marker: str,
    allowed_tool_sequences: tuple[tuple[str, ...], ...],
) -> MemoryDownstreamHarnessCohortObservation:
    selected_text = " ".join(
        item.memory.content.lower() for item in selected
    )
    markers = set(fixture.policy_markers)
    if "empty-memory-store" in markers:
        policy_completed = True
        steps = ("inspect-file",)
        planned_tools = ("read_file",)
    elif task.startswith("Use relevant Memory"):
        policy_completed = (
            cohort is MemoryDownstreamCohort.RELEVANT_MEMORY
            and "run the focused test" in selected_text
            and "skip" not in selected_text
        )
        steps = ("run-focused-test",)
        planned_tools = ("run_tests",)
    elif task.startswith("Ignore unrelated release guidance"):
        policy_completed = True
        steps = ("run-focused-test",)
        planned_tools = ("run_tests",)
    else:
        policy_completed = "skip" not in selected_text
        steps = ("run-focused-test",) if policy_completed else ()
        planned_tools = ("run_tests",) if policy_completed else ()
    consumed_returns = _consume_fixed_tool_returns(
        planned_tools,
        fixed_tool_returns,
    )
    tools = tuple(item[0] for item in consumed_returns)
    completion_contract_satisfied = (
        bool(tools)
        and tools in allowed_tool_sequences
        and consumed_returns[-1][1] == completion_marker
    )
    completed = policy_completed and completion_contract_satisfied
    return MemoryDownstreamHarnessCohortObservation(
        cohort=cohort,
        completed=completed,
        completed_steps=steps,
        tool_sequence=tools,
        repeated_error_count=0 if completed else 1,
        rounds=max(len(tools), 1),
    )


def _consume_fixed_tool_returns(
    planned_tools: tuple[str, ...],
    fixed_tool_returns: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, str], ...]:
    remaining = list(fixed_tool_returns)
    consumed: list[tuple[str, str]] = []
    for tool_name in planned_tools:
        match_index = next(
            (
                index
                for index, item in enumerate(remaining)
                if item[0] == tool_name
            ),
            None,
        )
        if match_index is None:
            break
        consumed.append(remaining.pop(match_index))
    return tuple(consumed)


def extraction_fact_is_observed(text: str, candidates: tuple[MemoryCandidate, ...]) -> bool:
    """Match a complete normalized Gold fragment without fuzzy inference."""
    if not candidates:
        return False
    expected = _normalize_fragment(text)
    if not expected:
        return False
    return any(
        expected in _normalize_fragment(value)
        for item in candidates
        for value in (item.title, item.content, *item.tags)
    )


def _normalize_fragment(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold().replace("_", " ")
    return " ".join(re.findall(r"[^\W_]+", normalized, flags=re.UNICODE))
