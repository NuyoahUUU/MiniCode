from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from minicode.agent.models import AgentStep
from minicode.agent.state import RunState, RunStatus, StepIdentity, TERMINAL_STATUSES
from minicode.runtime.run_lease import RunLeaseCheckpointEvidence
from minicode.skills.models import SkillDefinition


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ActiveSkillSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    stable_source: str
    definition_hash: str
    selection_source: str
    selected_at_step: int
    activation_revision: int
    allowed_tools: list[str] = Field(default_factory=list)
    permission: str
    boundary: str
    resource_inventory_digest: str
    estimated_instruction_tokens: int
    activated_at: datetime


@dataclass(frozen=True)
class ActiveSkillState:
    name: str
    stable_source: str
    definition_hash: str
    selection_source: str
    selected_at_step: int
    activation_revision: int
    allowed_tools: tuple[str, ...]
    permission: str
    boundary: str
    resource_inventory: tuple[str, ...]
    resource_inventory_digest: str
    estimated_instruction_tokens: int
    activated_at: datetime
    definition: SkillDefinition = field(repr=False, compare=False)

    @classmethod
    def from_definition(
        cls,
        definition: SkillDefinition,
        *,
        selection_source: str,
        selected_at_step: int,
        activation_revision: int,
        workspace: Path,
    ) -> "ActiveSkillState":
        canonical_definition = definition.model_dump(mode="json")
        canonical_definition.pop("content_hash", None)
        canonical_definition.pop("source", None)
        definition_hash = _definition_hash(
            definition,
            workspace=workspace,
            canonical_definition=canonical_definition,
        )
        inventory = tuple(
            sorted(
                [*definition.scripts, *definition.references, *definition.assets]
            )
        )
        return cls(
            name=definition.name,
            stable_source=_stable_source(definition, workspace),
            definition_hash=definition_hash,
            selection_source=selection_source,
            selected_at_step=selected_at_step,
            activation_revision=activation_revision,
            allowed_tools=tuple(definition.tools),
            permission=definition.permission,
            boundary=definition.boundary,
            resource_inventory=inventory,
            resource_inventory_digest=_stable_hash(list(inventory)),
            estimated_instruction_tokens=(len(definition.instructions) + 3) // 4,
            activated_at=utc_now(),
            definition=definition,
        )

    def to_checkpoint_snapshot(self) -> ActiveSkillSnapshot:
        return ActiveSkillSnapshot(
            name=self.name,
            stable_source=self.stable_source,
            definition_hash=self.definition_hash,
            selection_source=self.selection_source,
            selected_at_step=self.selected_at_step,
            activation_revision=self.activation_revision,
            allowed_tools=list(self.allowed_tools),
            permission=self.permission,
            boundary=self.boundary,
            resource_inventory_digest=self.resource_inventory_digest,
            estimated_instruction_tokens=self.estimated_instruction_tokens,
            activated_at=self.activated_at,
        )

    def to_context_dict(self) -> dict[str, Any]:
        return self.definition.model_dump(mode="json")


@dataclass(frozen=True)
class SkillTransition:
    previous_skill: str | None
    active_skill: str
    activation_revision: int
    selection_source: str
    selected_at_step: int
    changed_at: datetime


@dataclass(frozen=True)
class RunArtifactRef:
    artifact_id: str
    tool_call_id: str
    artifact_type: str
    sanitized_summary: str
    content_hash: str
    created_at: datetime


@dataclass(frozen=True)
class PermissionStateSummary:
    approved_count: int = 0
    denied_count: int = 0
    executable_tool_count: int = 0
    degraded_execution_count: int = 0
    last_decision_category: str | None = None
    last_risk_level: str | None = None
    current_effective_isolation_label: str | None = None


@dataclass(frozen=True)
class RunTerminationState:
    success: bool
    status: RunStatus
    reason_code: str
    sanitized_reason: str
    final_answer_present: bool
    completed_at: datetime
    last_step_id: str | None
    last_tool_call_id: str | None


@dataclass
class RunContext:
    state: RunState
    task: str
    workspace: Path
    max_steps: int
    started_at: datetime
    deadline_at: datetime | None = None
    tool_calls: Any = None
    checkpoint_sequence: int = 0
    revision: int = 0
    checkpoint_degraded: bool = False
    context_state_summary: dict[str, Any] = field(default_factory=dict)
    _active_skill: ActiveSkillState | None = field(default=None, repr=False)
    _attempted_skills: list[str] = field(default_factory=list, repr=False)
    _steps: list[AgentStep] = field(default_factory=list, repr=False)
    _artifact_refs: list[RunArtifactRef] = field(default_factory=list, repr=False)
    _permission_summary: PermissionStateSummary = field(
        default_factory=PermissionStateSummary,
        repr=False,
    )
    _termination: RunTerminationState | None = field(default=None, repr=False)
    _skill_transitions: list[SkillTransition] = field(
        default_factory=list,
        repr=False,
    )
    _current_step: StepIdentity | None = field(default=None, repr=False)
    _activity_lease_evidence: RunLeaseCheckpointEvidence | None = field(
        default=None,
        repr=False,
    )

    @classmethod
    def create(
        cls,
        *,
        state: RunState,
        task: str,
        workspace: Path,
        max_steps: int,
        deadline_at: datetime | None = None,
        tool_calls: Any = None,
    ) -> "RunContext":
        if tool_calls is None:
            from minicode.runtime.tool_ledger import ToolCallLedger

            tool_calls = ToolCallLedger(
                session_id=state.session_id,
                run_id=state.run_id,
            )
        return cls(
            state=state,
            task=task,
            workspace=workspace.expanduser().resolve(),
            max_steps=max_steps,
            started_at=utc_now(),
            deadline_at=deadline_at,
            tool_calls=tool_calls,
        )

    @property
    def active_skill(self) -> ActiveSkillState | None:
        return self._active_skill

    @property
    def active_skill_definition(self) -> SkillDefinition | None:
        return self._active_skill.definition if self._active_skill else None

    @property
    def attempted_skills(self) -> tuple[str, ...]:
        return tuple(self._attempted_skills)

    @property
    def steps(self) -> tuple[AgentStep, ...]:
        return tuple(self._steps)

    @property
    def artifact_refs(self) -> tuple[RunArtifactRef, ...]:
        return tuple(self._artifact_refs)

    @property
    def permission_summary(self) -> PermissionStateSummary:
        return self._permission_summary

    @property
    def termination(self) -> RunTerminationState | None:
        return self._termination

    @property
    def skill_transitions(self) -> tuple[SkillTransition, ...]:
        return tuple(self._skill_transitions)

    @property
    def current_step(self) -> StepIdentity | None:
        return self._current_step

    @property
    def activity_lease_evidence(self) -> RunLeaseCheckpointEvidence | None:
        return self._activity_lease_evidence

    def set_activity_lease_evidence(
        self,
        evidence: RunLeaseCheckpointEvidence,
    ) -> None:
        self._activity_lease_evidence = evidence
        self._touch()

    def begin_step(self, step_index: int) -> StepIdentity:
        self._current_step = self.state.begin_step(step_index)
        self._touch()
        return self._current_step

    def append_step(self, step: AgentStep) -> None:
        if self.state.status is not RunStatus.RUNNING:
            raise ValueError("Run must be running before appending a step.")
        if self._steps and step.index <= self._steps[-1].index:
            raise ValueError("Agent step indexes must be strictly increasing.")
        self._steps.append(step)
        self._touch()

    def activate_skill(
        self,
        definition: SkillDefinition,
        *,
        selection_source: str,
        selected_at_step: int,
    ) -> ActiveSkillState:
        previous = self._active_skill.name if self._active_skill else None
        activation_revision = (
            self._active_skill.activation_revision + 1
            if self._active_skill is not None
            else 1
        )
        active = ActiveSkillState.from_definition(
            definition,
            selection_source=selection_source,
            selected_at_step=selected_at_step,
            activation_revision=activation_revision,
            workspace=self.workspace,
        )
        self._active_skill = active
        self.record_skill_attempt(active.name)
        self._skill_transitions.append(
            SkillTransition(
                previous_skill=previous,
                active_skill=active.name,
                activation_revision=activation_revision,
                selection_source=selection_source,
                selected_at_step=selected_at_step,
                changed_at=active.activated_at,
            )
        )
        self._touch()
        return active

    def record_skill_attempt(self, skill_name: str) -> None:
        if skill_name not in self._attempted_skills:
            self._attempted_skills.append(skill_name)
            self._touch()

    def add_artifact_ref(self, artifact: RunArtifactRef) -> None:
        if any(item.artifact_id == artifact.artifact_id for item in self._artifact_refs):
            return
        self._artifact_refs.append(artifact)
        self._touch()

    def set_permission_summary(self, summary: PermissionStateSummary) -> None:
        self._permission_summary = summary
        self._touch()

    def terminate(
        self,
        *,
        success: bool,
        status: RunStatus,
        reason_code: str,
        sanitized_reason: str,
        final_answer_present: bool,
    ) -> RunTerminationState:
        if self._termination is not None or self.state.status in TERMINAL_STATUSES:
            raise ValueError("Run is already terminal.")
        if status not in TERMINAL_STATUSES:
            raise ValueError("Termination status must be terminal.")
        if success is not (status is RunStatus.SUCCEEDED):
            raise ValueError("Termination success must match the terminal status.")
        if status is RunStatus.SUCCEEDED:
            self.state.succeed()
        elif status is RunStatus.CANCELLED:
            self.state.cancel(reason_code)
        else:
            self.state.fail(reason_code)
        last_step = self._steps[-1] if self._steps else None
        last_tool_call = (
            self.tool_calls.records[-1]
            if self.tool_calls is not None and self.tool_calls.records
            else None
        )
        self._termination = RunTerminationState(
            success=success,
            status=status,
            reason_code=reason_code,
            sanitized_reason=sanitized_reason,
            final_answer_present=final_answer_present,
            completed_at=utc_now(),
            last_step_id=(
                last_step.step_id
                if last_step is not None
                else last_tool_call.step_id if last_tool_call is not None else None
            ),
            last_tool_call_id=(
                last_step.tool_call_id
                if last_step is not None and last_step.tool_call_id is not None
                else (
                    last_tool_call.tool_call_id
                    if last_tool_call is not None
                    else None
                )
            ),
        )
        self._touch()
        return self._termination

    def increment_checkpoint_sequence(self) -> int:
        self.checkpoint_sequence += 1
        self._touch()
        return self.checkpoint_sequence

    def mark_checkpoint_degraded(self) -> None:
        self.checkpoint_degraded = True
        self._touch()

    def set_context_state_summary(self, summary: dict[str, Any]) -> None:
        self.context_state_summary = dict(summary)
        self._touch()

    def _touch(self) -> None:
        self.revision += 1


def _stable_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _stable_source(definition: SkillDefinition, workspace: Path) -> str:
    source = definition.source or definition.resource_base or definition.name
    path = Path(source).expanduser()
    if path.is_absolute():
        try:
            return path.resolve().relative_to(workspace.expanduser().resolve()).as_posix()
        except ValueError:
            return path.name
    return path.as_posix()


def _definition_hash(
    definition: SkillDefinition,
    *,
    workspace: Path,
    canonical_definition: dict[str, Any],
) -> str:
    if definition.source:
        source_path = Path(definition.source).expanduser()
        if not source_path.is_absolute():
            source_path = workspace.expanduser().resolve() / source_path
        try:
            resolved = source_path.resolve()
            if resolved.is_relative_to(workspace.expanduser().resolve()) and resolved.is_file():
                return hashlib.sha256(resolved.read_bytes()).hexdigest()
        except OSError:
            pass
    return _stable_hash(canonical_definition)
