from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from minicode.agent.models import ToolResult
from minicode.execution.gateway import (
    AuthorizedExecutionGateway,
    ExecutionAuthorizationError,
)
from minicode.execution.models import ExecutionPermit
from minicode.security.models import ToolMetadata
from minicode.security.policy import SecurityPolicy
from minicode.security.redaction import Redactor
from minicode.skills.models import SkillDefinition


class EmptyArgs(BaseModel):
    pass


@dataclass(frozen=True)
class ToolContext:
    workspace: Path
    policy: SecurityPolicy
    active_skill: SkillDefinition | None = None
    redactor: Redactor = field(default_factory=Redactor)
    execution_gateway: AuthorizedExecutionGateway | None = None
    execution_permit: ExecutionPermit | None = None
    session_id: str | None = None
    run_id: str | None = None
    tool_call_id: str | None = None


class BaseTool(ABC):
    name: str
    description: str
    args_schema: type[BaseModel] = EmptyArgs
    metadata: ToolMetadata = ToolMetadata()
    is_executable: bool = False

    def invoke(self, context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        try:
            if self.is_executable:
                unexpected_fields = sorted(
                    set(arguments).difference(self.args_schema.model_fields)
                )
                if unexpected_fields:
                    raise ValueError(
                        "Unexpected executable Tool arguments: "
                        + ", ".join(unexpected_fields)
                    )
            args = (
                self.args_schema.model_validate(arguments, strict=True)
                if self.is_executable
                else self.args_schema(**arguments)
            )
            return self.run(context, args)
        except ExecutionAuthorizationError as exc:
            return ToolResult(
                name=self.name,
                ok=False,
                content=exc.error_code,
                error=exc.error_code,
                data={"error_code": exc.error_code},
            )
        except Exception as exc:
            error = context.redactor.redact_text(
                f"{type(exc).__name__}: {exc}"
            )
            return ToolResult(
                name=self.name,
                ok=False,
                content=str(error.sanitized),
                error=str(error.sanitized),
                data={
                    "redaction_count": error.redaction_count,
                    "redaction_categories": list(error.categories),
                },
            )

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "args_schema": self.args_schema.model_json_schema(),
            "metadata": self.metadata.model_dump(mode="json"),
        }

    @abstractmethod
    def run(self, context: ToolContext, args: BaseModel) -> ToolResult:
        raise NotImplementedError
