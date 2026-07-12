from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import StrEnum


class RunStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = {
    RunStatus.SUCCEEDED,
    RunStatus.FAILED,
    RunStatus.CANCELLED,
}


@dataclass(frozen=True)
class StepIdentity:
    step_index: int
    step_id: str
    model_call_id: str


@dataclass
class RunState:
    session_id: str
    run_id: str
    status: RunStatus = RunStatus.CREATED
    failure_reason: str | None = None
    _tool_parents: dict[str, str] = field(default_factory=dict, repr=False)

    @classmethod
    def create(cls, *, session_id: str, run_id: str) -> "RunState":
        return cls(session_id=session_id, run_id=run_id)

    def start(self) -> None:
        if self.status is not RunStatus.CREATED:
            raise ValueError(f"Run can start only from created, not {self.status}.")
        self.status = RunStatus.RUNNING

    def succeed(self) -> None:
        self._finish(RunStatus.SUCCEEDED, None)

    def fail(self, reason: str) -> None:
        self._finish(RunStatus.FAILED, reason)

    def cancel(self, reason: str) -> None:
        self._finish(RunStatus.CANCELLED, reason)

    def _finish(self, status: RunStatus, reason: str | None) -> None:
        if self.status in TERMINAL_STATUSES:
            raise ValueError(f"Run is already terminal: {self.status}.")
        if self.status is not RunStatus.RUNNING:
            raise ValueError("Run must be running before entering a terminal state.")
        self.status = status
        self.failure_reason = reason

    def begin_step(self, step_index: int) -> StepIdentity:
        if self.status is not RunStatus.RUNNING:
            raise ValueError("Run must be running before allocating a step.")
        return StepIdentity(
            step_index=step_index,
            step_id=_id("step"),
            model_call_id=self.new_model_call_id(),
        )

    def new_model_call_id(self) -> str:
        if self.status is not RunStatus.RUNNING:
            raise ValueError("Run must be running before allocating a model call.")
        return _id("model")

    def new_tool_call_id(self, *, step_id: str, parent_call_id: str) -> str:
        del step_id
        if self.status is not RunStatus.RUNNING:
            raise ValueError("Run must be running before allocating a ToolCall.")
        tool_call_id = _id("tool")
        self._tool_parents[tool_call_id] = parent_call_id
        return tool_call_id

    def tool_parent(self, tool_call_id: str) -> str:
        return self._tool_parents[tool_call_id]


def new_session_id() -> str:
    return _id("sess")


def new_run_id() -> str:
    return _id("run")


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"
