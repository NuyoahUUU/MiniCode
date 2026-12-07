from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from minicode.runtime.budget import current_budget, BudgetExhausted, budget_json
from minicode.llm.kimi import LLMAdapterError

from minicode.agent.events import (
    AgentEvent,
    ApprovalCallback,
    ApprovalRequest,
    RunEventCallback,
)
from minicode.agent.models import AgentRun, AgentStep, ToolResult
from minicode.agent.planner import PlannerState
from minicode.agent.state import RunStatus, new_run_id
from minicode.agent.termination import TerminationFacts, TerminationPolicy
from minicode.agent.tool_executor import ToolExecutionRequest
from minicode.agent.coordinators import (
    ContextSkillCoordinator,
    RunLifecycleCoordinator,
    ToolStepCoordinator,
)
from minicode.collaboration.coordinator import CollaborationCoordinator
from minicode.context.artifact_store import ArtifactStore
from minicode.context.builder import ContextBuilder
from minicode.context.compressor import ContextCompressor
from minicode.context.models import ModelRole
from minicode.llm.base import BaseLLM
from minicode.llm.resolver import SingleModelResolver
from minicode.execution.models import IsolationLevel
from minicode.harness.spec import HarnessSpec, default_harness
from minicode.memory.extractor import MemoryExtractor
from minicode.memory.store import MemoryStore, SQLiteStore
from minicode.repair.pytest_analyzer import PytestFailureAnalyzer
from minicode.runtime.permissions import PermissionBroker
from minicode.runtime.checkpoints import CheckpointBoundary
from minicode.runtime.run_context import RunArtifactRef, RunContext
from minicode.runtime.session import RuntimeSession
from minicode.runtime.evidence import (
    ExecutionEvidenceSnapshot,
    RuntimeEvidenceError,
)
from minicode.runtime.tool_lifecycle import RunToolCallLifecycle
from minicode.runtime.tool_ledger import (
    SideEffectClass,
    ToolCallStatus,
    classify_side_effect,
)
from minicode.security.approval import canonical_arguments_hash
from minicode.security.models import PermissionLevel
from minicode.security.policy import SecurityPolicy
from minicode.security.risk import assessment_to_result_content
from minicode.skills.discovery import ProgressiveSkillDiscovery
from minicode.skills.reroute import SkillRerouteFacts, SkillReroutePolicy
from minicode.skills.registry import SkillRegistry
from minicode.skills.router import SkillRouter
from minicode.skills.invocation import (
    SkillInvocationError,
    SkillInvocationResolver,
)
from minicode.tools.registry import ToolCallValidationError, ToolRegistry
from minicode.trace.logger import JSONLTraceLogger
from minicode.trace.projection import (
    project_context_built,
    project_context_compacted,
    project_model_completed,
    project_model_started,
    project_run_terminal,
    project_skill_discovery,
    project_skill_loaded,
    project_skill_rerouted,
    project_skill_selected,
)
from minicode.trace.schema import (
    RunStartedPayload,
    RuntimeNoticePayload,
    TraceEventType,
)

DEFAULT_MAX_STEPS = 10


@dataclass
class Agent:
    session: RuntimeSession
    workspace: Path
    max_steps: int
    registry: ToolRegistry
    llm: BaseLLM
    policy: SecurityPolicy
    context_builder: ContextBuilder
    trace: JSONLTraceLogger
    store: SQLiteStore
    skill_registry: SkillRegistry
    skill_router: SkillRouter
    artifact_store: ArtifactStore
    context_compressor: ContextCompressor
    memory_store: MemoryStore
    memory_extractor: MemoryExtractor
    collaboration_coordinator: CollaborationCoordinator
    permission_broker: PermissionBroker
    last_run_context: RunContext | None = None

    def evidence_snapshot(self, agent_run: AgentRun) -> ExecutionEvidenceSnapshot:
        """Expose post-run evidence through the Runtime-owned reader."""
        if agent_run.run_id is None:
            raise RuntimeEvidenceError(
                "runtime_evidence_unavailable",
                "Agent run has no runtime identity.",
            )
        if self.last_run_context is None:
            raise RuntimeEvidenceError(
                "runtime_evidence_unavailable",
                "Agent did not retain RunContext evidence.",
            )
        return self.session.evidence_reader.snapshot(
            agent_run.run_id,
            run_context=self.last_run_context,
            agent_run=agent_run,
        )

    @classmethod
    def create(
        cls,
        workspace: Path,
        max_steps: int | None = None,
        *,
        llm_override: BaseLLM | None = None,
        harness: HarnessSpec | None = None,
    ) -> "Agent":
        resolved_harness = harness if harness is not None else default_harness()
        effective_max_steps = (
            max_steps if max_steps is not None else resolved_harness.control.max_steps
        )
        session = RuntimeSession.create(
            workspace,
            llm_override=llm_override,
            harness=resolved_harness,
        )
        return cls(
            session=session,
            workspace=session.workspace,
            max_steps=effective_max_steps,
            registry=session.registry,
            llm=session.llm,
            policy=session.policy,
            context_builder=session.context_builder,
            trace=session.trace,
            store=session.store,
            skill_registry=session.skill_registry,
            skill_router=session.skill_router,
            artifact_store=session.artifact_store,
            context_compressor=session.context_compressor,
            memory_store=session.memory_store,
            memory_extractor=session.memory_extractor,
            collaboration_coordinator=session.collaboration_coordinator,
            permission_broker=session.permission_broker,
        )

    def run(
        self,
        task: str,
        persist_memory: bool = True,
        approved: bool = False,
        conversation_history: list[dict[str, str]] | None = None,
        on_event: RunEventCallback | None = None,
        approval_callback: ApprovalCallback | None = None,
    ) -> AgentRun:
        def emit(kind: str, **payload: object) -> None:
            if on_event is not None:
                on_event(AgentEvent(kind=kind, payload=payload))

        original_task = task
        manual_resolution = None
        manual_error: SkillInvocationError | None = None
        try:
            manual_resolution = SkillInvocationResolver().resolve(
                task,
                self.skill_registry,
            )
        except SkillInvocationError as exc:
            manual_error = exc
        slash_command = None
        if manual_resolution is not None:
            task = manual_resolution.invocation.task
        elif manual_error is None:
            slash_command = self.session.command_registry.resolve(task)
        if slash_command is not None:
            command, resolved_task = slash_command
            task = resolved_task

        run_lifecycle = RunLifecycleCoordinator(
            session=self.session,
            workspace=self.workspace,
            max_steps=self.max_steps,
            run_id_factory=new_run_id,
            on_context_created=lambda context: setattr(
                self,
                "last_run_context",
                context,
            ),
        )
        lifecycle_handle = run_lifecycle.start_run(task)
        run_id = lifecycle_handle.run_id
        run_state = lifecycle_handle.run_state
        run_context = lifecycle_handle.run_context
        checkpoint_service = lifecycle_handle.checkpoint_service
        run_lease = lifecycle_handle.run_lease
        self.last_run_context = run_context
        lease_released = False

        def release_run_lease() -> None:
            nonlocal lease_released
            if lease_released:
                return
            lease_released = True
            try:
                run_lease.release()
            except Exception as exc:
                safe_error = str(
                    self.session.redactor.redact_text(
                        f"{type(exc).__name__}: {exc}"
                    ).sanitized
                )
                try:
                    self.trace.record(
                        TraceEventType.RUNTIME_NOTICE,
                        RuntimeNoticePayload(
                            code="run.lease_release_failed",
                            outcome=type(exc).__name__,
                            sanitized_summary=safe_error,
                        ),
                    )
                except Exception:
                    pass

        written_memories: list[dict[str, object]] = []
        try:
            run_context.set_activity_lease_evidence(run_lease.evidence)
            run_state.start()
            tool_lifecycle = RunToolCallLifecycle(
                context=run_context,
                checkpoints=checkpoint_service,
                redactor=self.session.redactor,
                trace=self.trace,
            )
            try:
                self.trace.record(
                    TraceEventType.RUN_STARTED,
                    RunStartedPayload(
                        max_steps=run_context.max_steps,
                        provider=getattr(
                            self.llm,
                            "provider_name",
                            type(self.llm).__name__,
                        ),
                        model=getattr(self.llm, "model_name", None),
                        effective_isolation=IsolationLevel.HARDENED_PROCESS.value,
                        recovery_capable=run_lease.evidence.recovery_capable,
                    ),
                )
            finally:
                checkpoint_service.checkpoint(
                    run_context,
                    CheckpointBoundary.RUN_STARTED,
                )
            if manual_error is not None:
                raise manual_error
            del original_task

            skill_discovery = ProgressiveSkillDiscovery(
                registry=self.skill_registry,
                lexical_router=self.skill_router,
            )
            route_result = (
                manual_resolution.route_result
                if manual_resolution is not None
                else skill_discovery.discover(
                    task,
                    self.llm,
                    model_call_id_factory=run_state.new_model_call_id,
                )
            )
            all_tool_specs = self.registry.tool_specs()
            registered_tool_names = {
                str(spec["name"]) for spec in all_tool_specs
            }

            harness = getattr(self.session, "harness", None) or default_harness()
            context_skill = ContextSkillCoordinator()
            activation = context_skill.activate_route(
                route_result,
                task=task,
                run_context=run_context,
                registered_tool_names=registered_tool_names,
                collaboration_coordinator=self.collaboration_coordinator,
                memory_store=self.memory_store,
                selected_at_step=0,
                selection_source=(
                    "manual"
                    if manual_resolution is not None
                    else "slash_command" if slash_command is not None else None
                ),
                memory_retrieval_limit=harness.context.memory_retrieval_limit,
            )
            skill_catalog = activation["skill_catalog"]
            candidate_skills = activation["candidate_skills"]
            declared_skill_tools = activation["declared_skill_tools"]
            authorized_skill_tools = activation["authorized_skill_tools"]
            unavailable_skill_tools = activation["unavailable_skill_tools"]
            collaboration_plan = activation["collaboration_plan"]
            collaboration_payload = activation["collaboration_payload"]
            retrieved_memories = activation["retrieved_memories"]
            try:
                self.trace.record_projection(project_skill_discovery(route_result))
                self.trace.record_projection(
                    project_skill_selected(run_context, route_result)
                )
                if run_context.active_skill is not None:
                    self.trace.record_projection(
                        project_skill_loaded(
                            run_context,
                            authorized_tool_names=authorized_skill_tools,
                        )
                    )
            finally:
                if run_context.active_skill is not None:
                    checkpoint_service.checkpoint(
                        run_context,
                        CheckpointBoundary.SKILL_ACTIVATED,
                    )

            def active_skill_name() -> str | None:
                return (
                    run_context.active_skill.name
                    if run_context.active_skill is not None
                    else None
                )

            permission_events: list[dict[str, object]] = []
            final_answer: str | None = None
            failure_reason: str | None = None
            success = False
            collaboration_stage_index = -1
            collaboration_denied = False
            permission_denied = False
            reroute_attempts = 0
            for hook_event in self.session.hooks.emit(
                "session_start",
                {
                    "run_id": run_id,
                    "task": task,
                    "workspace": str(self.workspace),
                },
            ):
                del hook_event
        except KeyboardInterrupt:
            try:
                if run_state.status is RunStatus.RUNNING:
                    run_context.terminate(
                        success=False,
                        status=RunStatus.CANCELLED,
                        reason_code="keyboard_interrupt",
                        sanitized_reason="Run cancelled by keyboard interrupt.",
                        final_answer_present=False,
                    )
                    checkpoint_service.checkpoint(
                        run_context,
                        CheckpointBoundary.RUN_CANCELLED,
                    )
                self._record_cancelled_run(
                    run_id=run_id,
                    run_context=run_context,
                    written_memories=written_memories,
                    emit=emit,
                )
            finally:
                release_run_lease()
            raise
        except Exception as exc:
            try:
                if run_state.status is RunStatus.RUNNING:
                    safe_error = str(
                        self.session.redactor.redact_text(
                            f"{type(exc).__name__}: {exc}"
                        ).sanitized
                    )
                    run_context.terminate(
                        success=False,
                        status=RunStatus.FAILED,
                        reason_code="agent_exception",
                        sanitized_reason=safe_error,
                        final_answer_present=False,
                    )
                    checkpoint_service.checkpoint(
                        run_context,
                        CheckpointBoundary.RUN_FAILED,
                    )
                self._record_failed_run(
                    run_id=run_id,
                    run_context=run_context,
                    written_memories=written_memories,
                    error=exc,
                )
            finally:
                release_run_lease()
            raise

        try:
            for index in range(1, self.max_steps + 1):
                try:
                    if current_budget() is not None:
                        current_budget().check()
                except BudgetExhausted as exc:
                    failure_reason = exc.reason
                    break
                step_identity = run_context.begin_step(index)
                visible_names = self.collaboration_coordinator.visible_tool_names(
                    collaboration_plan,
                    collaboration_stage_index,
                )
                callable_tools = [
                    spec
                    for spec in all_tool_specs
                    if str(spec["name"]) in visible_names
                ]
                output_reserve = (
                    harness.context.output_reserve_tokens
                    if harness.context.output_reserve_tokens is not None
                    else self.session.llm_settings.max_tokens
                )
                context_snapshot = ContextSkillCoordinator().build_request(
                    task=task,
                    workspace=self.workspace,
                    context_budget_tokens=(
                        self.context_builder.max_chars // 4
                        + output_reserve
                    ),
                    output_reserve_tokens=output_reserve,
                    project_rules=self.session.config.project_rule_sources,
                    tool_specs=callable_tools,
                    active_skill=(
                        run_context.active_skill.to_context_dict()
                        if run_context.active_skill is not None
                        else None
                    ),
                    conversation_history=conversation_history,
                    memories=retrieved_memories,
                    steps=run_context.steps,
                    approved=approved,
                    collaboration_plan=collaboration_payload,
                    skill_catalog=skill_catalog,
                    prompt_policy=harness.prompt,
                )
                resolved_context = context_snapshot.resolved_context
                model_request = context_snapshot.model_request
                included_step_indexes = list(context_snapshot.included_step_indexes)
                dropped_step_indexes = list(context_snapshot.dropped_step_indexes)
                context_truncated = context_snapshot.truncated
                run_context.set_context_state_summary(
                    {
                        "included_step_indexes": included_step_indexes,
                        "dropped_step_indexes": dropped_step_indexes,
                        "truncated": context_truncated,
                        "context_tokens": resolved_context.usage.total_tokens,
                    }
                )
                self.trace.record_projection(
                    project_context_built(run_context, resolved_context)
                )
                model = SingleModelResolver(self.llm).resolve(ModelRole.EXECUTOR)
                provider_name = getattr(
                    self.llm,
                    "provider_name",
                    type(self.llm).__name__,
                )
                model_name = getattr(self.llm, "model_name", None)
                self.trace.record_projection(
                    project_model_started(
                        run_context,
                        resolved_context,
                        provider=provider_name,
                        model=model_name,
                        role=ModelRole.EXECUTOR,
                    )
                )
                model_started_ns = self.trace.clock.monotonic_ns()
                try:
                    if on_event is None:
                        response = model.next_model_response(
                            model_request,
                            list(run_context.steps),
                        )
                    else:
                        response = model.next_model_response(
                            model_request,
                            list(run_context.steps),
                            on_text_delta=lambda delta: emit(
                                "text_delta",
                                text=delta,
                            ),
                        )
                    if current_budget() is not None:
                        current_budget().check()
                except BudgetExhausted as exc:
                    failure_reason = exc.reason
                    break
                except LLMAdapterError as exc:
                    safe_detail = self.registry.redactor.redact_text(
                        f"{type(exc).__name__}: {exc}"
                    ).sanitized[:300]
                    try:
                        self.trace.record(
                            TraceEventType.RUNTIME_NOTICE,
                            RuntimeNoticePayload(
                                code="model.provider_failure",
                                outcome="failed",
                                sanitized_summary=safe_detail,
                            ),
                            step_id=step_identity.step_id,
                            model_call_id=step_identity.model_call_id,
                        )
                    except Exception:
                        pass
                    failure_reason = "provider_failure"
                    break
                response_metadata: dict[str, object] = {}
                if response.provider is None:
                    response_metadata["provider"] = provider_name
                if response.model is None and model_name is not None:
                    response_metadata["model"] = model_name
                if response_metadata:
                    response = response.model_copy(update=response_metadata)
                self.trace.record_projection(
                    project_model_completed(
                        run_context,
                        resolved_context,
                        response,
                        role=ModelRole.EXECUTOR,
                        duration_ms=max(
                            (
                                self.trace.clock.monotonic_ns()
                                - model_started_ns
                            )
                            // 1_000_000,
                            0,
                        ),
                    )
                )
                tool_call_id: str | None = None
                if response.tool_call is not None:
                    tool_call_id = run_state.new_tool_call_id(
                        step_id=step_identity.step_id,
                        parent_call_id=step_identity.model_call_id,
                    )
                    try:
                        normalized_call = self.registry.normalize_call(
                            response.tool_call
                        )
                    except ToolCallValidationError as exc:
                        tool_lifecycle.proposed(
                            tool_call_id=tool_call_id,
                            step_id=step_identity.step_id,
                            parent_model_call_id=step_identity.model_call_id,
                            tool_name=response.tool_call.name,
                            normalized_arguments_hash=canonical_arguments_hash(
                                response.tool_call.arguments
                            ),
                            sanitized_arguments_summary=str(
                                self.session.redactor.redact_text(
                                    self._safe_arguments_summary(response.tool_call)
                                ).sanitized
                            ),
                            permission_classification=PermissionLevel.DANGEROUS.value,
                            side_effect_class=SideEffectClass.OTHER_EFFECT,
                        )
                        tool_lifecycle.rejected(
                            tool_call_id,
                            error_code="strict_schema_validation_failed",
                            sanitized_error_summary=str(exc),
                            risk_classification=PermissionLevel.DANGEROUS.value,
                        )
                        failure_reason = "invalid_tool_call"
                        final_answer = str(exc)
                        break
                    response = response.model_copy(
                        update={"tool_call": normalized_call}
                    )
                    tool = self.registry.get(normalized_call.name)
                    tool_lifecycle.proposed(
                        tool_call_id=tool_call_id,
                        step_id=step_identity.step_id,
                        parent_model_call_id=step_identity.model_call_id,
                        tool_name=normalized_call.name,
                        normalized_arguments_hash=canonical_arguments_hash(
                            normalized_call.arguments
                        ),
                        sanitized_arguments_summary=str(
                            self.session.redactor.redact_text(
                                self._safe_arguments_summary(normalized_call)
                            ).sanitized
                        ),
                        permission_classification=tool.metadata.permission_level.value,
                        side_effect_class=self._side_effect_class(
                            tool.metadata.permission_level,
                            is_executable=tool.is_executable,
                        ),
                    )
                if response.final_answer:
                    final_answer = response.final_answer
                    break

                if response.tool_call is None:
                    final_answer = self.context_builder.summarize(
                        task,
                        list(run_context.steps),
                    )
                    break

                assert tool_call_id is not None
                tool_execution_request = ToolExecutionRequest(
                    session_id=self.session.session_id,
                    run_id=run_id,
                    step_index=index,
                    step_id=step_identity.step_id,
                    model_call_id=step_identity.model_call_id,
                    tool_call_id=tool_call_id,
                    parent_call_id=step_identity.model_call_id,
                    tool_call=response.tool_call,
                    collaboration_plan=collaboration_plan,
                    collaboration_stage_index=collaboration_stage_index,
                    approved=approved,
                    approval_callback=approval_callback,
                    active_skill=run_context.active_skill_definition,
                )
                tool_step = ToolStepCoordinator(
                    registry=self.registry,
                    collaboration=self.collaboration_coordinator,
                    permission_broker=self.permission_broker,
                    hooks=self.session.hooks,
                    trace=self.trace,
                    policy=self.policy,
                    workspace=self.workspace,
                    emit=emit,
                    approval_broker=self.session.approval_broker,
                    execution_gateway=self.session.execution_gateway,
                    redactor=self.session.redactor,
                )
                try:
                    execution = tool_step.execute(
                        tool_execution_request,
                        lifecycle=tool_lifecycle,
                    )
                except BudgetExhausted as exc:
                    failure_reason = exc.reason
                    break
                result = execution.result
                collaboration_stage_index = execution.collaboration_stage_index
                collaboration_denied = (
                    collaboration_denied or execution.collaboration_denied
                )
                permission_denied = permission_denied or execution.permission_denied
                if execution.permission_event is not None:
                    permission_events.append(execution.permission_event)
                try:
                    if result.name == "run_tests" and not result.ok:
                        failure_reports = [
                            report.model_dump()
                            for report in PytestFailureAnalyzer().analyze(
                                result.content
                            )
                        ]
                        result.data["failure_reports"] = failure_reports
                    result = self.context_compressor.compress(
                        response.tool_call,
                        result,
                    )
                    step = AgentStep(
                        index=index,
                        step_id=step_identity.step_id,
                        model_call_id=step_identity.model_call_id,
                        tool_call_id=tool_call_id,
                        parent_call_id=step_identity.model_call_id,
                        thought=response.thought,
                        tool_call=response.tool_call,
                        tool_result=result,
                    )
                    run_context.append_step(step)
                    if result.raw_output_artifact_id is not None:
                        artifact = self.artifact_store.get(
                            result.raw_output_artifact_id
                        )
                        run_context.add_artifact_ref(
                            RunArtifactRef(
                                artifact_id=artifact.id,
                                tool_call_id=tool_call_id,
                                artifact_type=artifact.type,
                                sanitized_summary=artifact.summary,
                                content_hash=str(
                                    artifact.metadata.get(
                                        "stored_content_sha256",
                                        "",
                                    )
                                ),
                                created_at=datetime.fromisoformat(
                                    artifact.created_at
                                ),
                            )
                        )
                        self.trace.record_projection(
                            project_context_compacted(
                                run_context,
                                tool_call_id=tool_call_id,
                                tool_name=result.name,
                                artifact_id=artifact.id,
                                original_chars=int(result.data.get("raw_chars", 0)),
                                stored_size_bytes=int(
                                    artifact.metadata.get("stored_size_bytes", 0)
                                ),
                                observation_chars=len(
                                    result.compressed_observation or result.content
                                ),
                            )
                        )
                except Exception:
                    tool_lifecycle.completed(tool_call_id, result)
                    raise
                tool_lifecycle.completed(tool_call_id, result)
                emit(
                    "tool_finished",
                    tool_name=result.name,
                    ok=result.ok,
                    summary=(
                        result.compressed_observation or result.content
                    ).replace("\n", " ")[:240],
                )
                if execution.tool_executed:
                    tool_step.after_tool(tool_execution_request, result)

                progress_signal = PlannerState(
                    list(run_context.steps)
                ).unchanged_read_only_observation(
                    registry=self.registry,
                    workspace=self.workspace,
                    equivalent_threshold=(
                        harness.control.no_progress_equivalent_observations
                    ),
                    semantic_redundant_threshold=(
                        harness.control.no_progress_semantic_redundant_calls
                    ),
                )
                if progress_signal is not None:
                    reroute_decision = SkillReroutePolicy(
                        enabled=harness.control.skill_reroute_enabled,
                        max_attempts=harness.control.max_skill_reroute_attempts,
                    ).decide(
                        SkillRerouteFacts(
                            trigger="no_progress_unchanged_observation",
                            current_skill=active_skill_name(),
                            reroute_attempts=reroute_attempts,
                            steps_remaining=self.max_steps - index,
                            collaboration_denied=collaboration_denied,
                            permission_denied=permission_denied,
                        )
                    )
                    if reroute_decision.allowed:
                        reroute_attempts += 1
                        latest_observation = (
                            result.compressed_observation or result.content
                        )[:1200]
                        reroute_task = (
                            f"Original task: {task}\n"
                            "Reroute reason: repeated unchanged read-only "
                            f"observation from {progress_signal.tool_name}.\n"
                            f"Latest observation: {latest_observation}"
                        )
                        reroute_result = skill_discovery.discover(
                            reroute_task,
                            self.llm,
                            excluded_skills=set(run_context.attempted_skills),
                            model_call_id_factory=run_state.new_model_call_id,
                        )
                        rerouted_skill = (
                            reroute_result.selected_skill.name
                            if reroute_result.selected_skill is not None
                            else None
                        )
                        if (
                            rerouted_skill is not None
                            and rerouted_skill not in run_context.attempted_skills
                        ):
                            route_result = reroute_result
                            self.trace.record_projection(
                                project_skill_discovery(route_result)
                            )
                            activation = context_skill.activate_route(
                                route_result,
                                task=task,
                                run_context=run_context,
                                registered_tool_names=registered_tool_names,
                                collaboration_coordinator=self.collaboration_coordinator,
                                memory_store=self.memory_store,
                                selected_at_step=index,
                                selection_source="reroute",
                                memory_retrieval_limit=harness.context.memory_retrieval_limit,
                            )
                            skill_catalog = activation["skill_catalog"]
                            candidate_skills = activation["candidate_skills"]
                            declared_skill_tools = activation["declared_skill_tools"]
                            authorized_skill_tools = activation["authorized_skill_tools"]
                            unavailable_skill_tools = activation["unavailable_skill_tools"]
                            collaboration_plan = activation["collaboration_plan"]
                            collaboration_payload = activation["collaboration_payload"]
                            retrieved_memories = activation["retrieved_memories"]
                            collaboration_stage_index = -1
                            try:
                                self.trace.record_projection(
                                    project_skill_selected(run_context, route_result)
                                )
                                self.trace.record_projection(
                                    project_skill_loaded(
                                        run_context,
                                        authorized_tool_names=authorized_skill_tools,
                                    )
                                )
                                self.trace.record_projection(
                                    project_skill_rerouted(
                                        run_context,
                                        trigger_code=(
                                            "no_progress_unchanged_observation"
                                        ),
                                        reroute_attempt=reroute_attempts,
                                    )
                                )
                            finally:
                                checkpoint_service.checkpoint(
                                    run_context,
                                    CheckpointBoundary.SKILL_REROUTED,
                                )
                            continue
                    failure_reason = "no_progress_unchanged_observation"
                    final_answer = self._no_progress_answer(
                        tool_name=progress_signal.tool_name,
                        tool_call=response.tool_call,
                    )
                    break

            else:
                # A fully consumed loop is a resource stop, even when the last
                # tool observed a failing test. Preserve explicit earlier stops.
                failure_reason = ("permission_denied" if permission_denied else
                                  "collaboration_stage_denied" if collaboration_denied else
                                  "max_steps_exhausted")

            if current_budget() is not None:
                if failure_reason == "max_steps_exhausted":
                    with current_budget().lock:
                        current_budget().reason = failure_reason
                try:
                    current_budget().check()
                except BudgetExhausted as exc:
                    failure_reason = exc.reason
                self.trace.record(
                    TraceEventType.RUNTIME_NOTICE,
                    RuntimeNoticePayload(code="run.budget",
                                         sanitized_summary=budget_json(current_budget())),
                )
            gate_results = self.collaboration_coordinator.evaluate_quality_gates(
                plan=collaboration_plan,
                steps=list(run_context.steps),
                approved=approved,
            )
            final_answer_present = final_answer is not None
            if final_answer is None:
                final_answer = self.context_builder.summarize(
                    task,
                    list(run_context.steps),
                )
            if failure_reason is None:
                decision = TerminationPolicy().decide(
                    TerminationFacts(
                        selected_skill=active_skill_name(),
                        steps=list(run_context.steps),
                        gate_results=gate_results,
                        collaboration_denied=collaboration_denied,
                        permission_denied=permission_denied,
                        final_answer_present=final_answer_present,
                    )
                )
                failure_reason = decision.failure_reason
                success = decision.success
            else:
                success = False
            if failure_reason:
                final_answer = self._prepend_failure_notice(
                    final_answer,
                    failure_reason,
                )

            if success and persist_memory and active_skill_name() is not None:
                candidates = self.memory_extractor.extract_success(
                    task=task,
                    source_trace_id=self.trace.run_id,
                    selected_skill=active_skill_name(),
                    steps=list(run_context.steps),
                    final_answer=final_answer,
                )
                for candidate in candidates:
                    record = self.memory_store.observe_candidate(candidate)
                    written_memories.append(record.model_dump())

            terminal_reason = failure_reason or "completed"
            if success:
                run_lifecycle.finish_success(
                    lifecycle_handle,
                    reason_code=terminal_reason,
                    sanitized_reason=str(
                        self.session.redactor.redact_text(
                            terminal_reason
                        ).sanitized
                    ),
                    final_answer_present=bool(final_answer),
                )
            else:
                run_context.terminate(
                    success=False,
                    status=RunStatus.FAILED,
                    reason_code=terminal_reason,
                    sanitized_reason=str(
                        self.session.redactor.redact_text(
                            terminal_reason
                        ).sanitized
                    ),
                    final_answer_present=bool(final_answer),
                )
                checkpoint_service.checkpoint(
                    run_context,
                    CheckpointBoundary.RUN_FAILED,
                )
            for hook_event in self.session.hooks.emit(
                "run_finish",
                {
                    "run_id": run_id,
                    "success": success,
                    "failure_reason": failure_reason,
                    "final_answer": final_answer,
                },
            ):
                del hook_event
            self.trace.record_projection(project_run_terminal(run_context))
            self.session.trace_persistence.finish_run(
                run_id, status="success" if success else "failed"
            )
            emit(
                "run_finished",
                success=success,
                failure_reason=failure_reason,
                trace_path=str(self.trace.path),
            )
            return AgentRun(
                task=task,
                workspace=str(self.workspace),
                final_answer=final_answer,
                steps=list(run_context.steps),
                trace_path=str(self.trace.path),
                success=success,
                selected_skill=active_skill_name(),
                skill_score=route_result.skill_score,
                skill_route_source=route_result.route_source,
                skill_fallback_reason=route_result.fallback_reason,
                candidate_skills=candidate_skills,
                retrieved_memories=retrieved_memories,
                written_memories=written_memories,
                permission_events=permission_events,
                collaboration_plan=collaboration_payload,
                session_id=run_state.session_id,
                run_id=run_state.run_id,
                status=run_state.status.value,
                checkpoint_degraded=run_context.checkpoint_degraded,
            )
        except KeyboardInterrupt:
            if run_state.status is RunStatus.RUNNING:
                run_context.terminate(
                    success=False,
                    status=RunStatus.CANCELLED,
                    reason_code="keyboard_interrupt",
                    sanitized_reason="Run cancelled by keyboard interrupt.",
                    final_answer_present=False,
                )
                checkpoint_service.checkpoint(
                    run_context,
                    CheckpointBoundary.RUN_CANCELLED,
                )
            self._record_cancelled_run(
                run_id=run_id,
                run_context=run_context,
                written_memories=written_memories,
                emit=emit,
            )
            raise
        except Exception as exc:
            if run_state.status is RunStatus.RUNNING:
                safe_error = str(
                    self.session.redactor.redact_text(
                        f"{type(exc).__name__}: {exc}"
                    ).sanitized
                )
                run_context.terminate(
                    success=False,
                    status=RunStatus.FAILED,
                    reason_code="agent_exception",
                    sanitized_reason=safe_error,
                    final_answer_present=False,
                )
                checkpoint_service.checkpoint(
                    run_context,
                    CheckpointBoundary.RUN_FAILED,
                )
            self._record_failed_run(
                run_id=run_id,
                run_context=run_context,
                written_memories=written_memories,
                error=exc,
            )
            raise
        finally:
            release_run_lease()

    @staticmethod
    def _critical_failure_reason(
        *,
        selected_skill: str | None,
        steps: list[AgentStep],
        gate_results: list,
        collaboration_denied: bool,
        permission_denied: bool,
    ) -> str | None:
        return TerminationPolicy.critical_failure_reason(
            TerminationFacts(
                selected_skill=selected_skill,
                steps=steps,
                gate_results=gate_results,
                collaboration_denied=collaboration_denied,
                permission_denied=permission_denied,
                final_answer_present=True,
            )
        )

    @staticmethod
    def _prepend_failure_notice(final_answer: str, failure_reason: str) -> str:
        messages = {
            "max_steps_exhausted": (
                "Run incomplete: maximum step budget exhausted before the agent "
                "produced a final answer."
            ),
            "critical_verification_missing": (
                "Run failed: critical verification missing; no final validation "
                "tool result was observed."
            ),
            "critical_verification_failed": (
                "Run failed: critical verification failed; final validation "
                "tool result did not pass."
            ),
            "initial_pytest_failure_missing": (
                "Run failed: initial pytest failure was not captured, so the "
                "repair workflow had no failure to analyze."
            ),
            "collaboration_stage_denied": (
                "Run failed: a tool call was denied by the collaboration stage "
                "plan."
            ),
            "collaboration_quality_gate_failed": (
                "Run failed: a collaboration quality gate did not pass."
            ),
            "permission_denied": (
                "Run failed: a tool call did not pass permission review."
            ),
            "no_progress_unchanged_observation": (
                "Run stopped: repeated workspace searches produced no new "
                "information."
            ),
            "invalid_tool_call": (
                "Run failed: the model returned a ToolCall that did not match "
                "the registered strict argument schema."
            ),
            "tool_execution_failed": (
                "Run failed: Tool execution failed, and no later successful "
                "Tool observation recovered it."
            ),
        }
        return f"{messages.get(failure_reason, 'Run failed.')}\n\n{final_answer}"

    def _no_progress_answer(self, *, tool_name: str, tool_call) -> str:
        target = str(
            tool_call.arguments.get("pattern")
            or tool_call.arguments.get("path")
            or "the requested target"
        )
        return "\n".join(
            [
                f"Repeated {tool_name} calls returned an unchanged observation.",
                f"Current workspace: {self.workspace}",
                f"Search target: {target}",
                "If the target is another local project, restart MiniCode from "
                "that project or run:",
                "`minicode --workspace /absolute/path/to/project`",
            ]
        )

    def _record_cancelled_run(
        self,
        *,
        run_id: str,
        run_context: RunContext,
        written_memories: list[dict[str, object]],
        emit,
    ) -> None:
        self._remove_written_memories(written_memories)
        try:
            self.trace.record_projection(project_run_terminal(run_context))
        finally:
            self.session.trace_persistence.finish_run(run_id, status="cancelled")
        emit(
            "run_finished",
            success=False,
            failure_reason="cancelled",
            trace_path=str(self.trace.path),
        )

    def _record_failed_run(
        self,
        *,
        run_id: str,
        run_context: RunContext,
        written_memories: list[dict[str, object]],
        error: Exception,
    ) -> None:
        self._remove_written_memories(written_memories)
        try:
            if run_context.termination is None:
                safe_error = str(
                    self.session.redactor.redact_text(
                        f"{type(error).__name__}: {error}"
                    ).sanitized
                )
                if run_context.state.status is RunStatus.CREATED:
                    run_context.state.start()
                run_context.terminate(
                    success=False,
                    status=RunStatus.FAILED,
                    reason_code="agent_setup_failed",
                    sanitized_reason=safe_error,
                    final_answer_present=False,
                )
            self.trace.record_projection(project_run_terminal(run_context))
        finally:
            self.session.trace_persistence.finish_run(run_id, status="failed")

    def _remove_written_memories(
        self,
        written_memories: list[dict[str, object]],
    ) -> list[str]:
        removed_memory_ids: list[str] = []
        for memory in written_memories:
            memory_id = str(memory.get("id") or "")
            if memory_id and self.memory_store.delete_memory(memory_id):
                removed_memory_ids.append(memory_id)
        return removed_memory_ids

    @staticmethod
    def _safe_arguments_summary(tool_call) -> str:
        arguments = tool_call.arguments
        if tool_call.name == "run_command":
            command = str(arguments.get("command", ""))[:240]
            cwd = str(arguments.get("cwd", "."))[:120]
            return f"command={command!r}, cwd={cwd!r}"
        if tool_call.name == "apply_patch":
            path = str(arguments.get("path", ""))[:240]
            dry_run = bool(arguments.get("dry_run", True))
            return f"path={path!r}, dry_run={dry_run}"
        path = str(arguments.get("path", "."))[:240]
        return f"path={path!r}"

    @staticmethod
    def _side_effect_class(
        permission_level: PermissionLevel,
        *,
        is_executable: bool,
    ) -> SideEffectClass:
        return classify_side_effect(
            permission_level,
            is_executable=is_executable,
        )
