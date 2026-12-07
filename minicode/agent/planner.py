from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from minicode.agent.models import AgentStep, ToolResult
from minicode.tools.registry import ToolRegistry


ARTIFACT_ID_RE = re.compile(r"\bart_[0-9a-f]+\b")
VOLATILE_OBSERVATION_KEYS = {"artifact_id", "raw_output_artifact_id"}
NO_PROGRESS_EQUIVALENT_OBSERVATIONS = 3
NO_PROGRESS_SEMANTIC_REDUNDANT_CALLS = 2


@dataclass(frozen=True)
class NoProgressSignal:
    tool_name: str
    prior_step: int
    current_step: int
    call_fingerprint: str
    observation_fingerprint: str


@dataclass(frozen=True)
class PlannerState:
    """Small helper for querying completed tool calls in the loop."""

    steps: list[AgentStep]

    def has_called(self, tool_name: str, path: str | None = None) -> bool:
        for step in self.steps:
            call = step.tool_call
            if call is None or call.name != tool_name:
                continue
            if path is None or call.arguments.get("path") == path:
                return True
        return False

    def files_from_last_list(self) -> list[str]:
        for step in reversed(self.steps):
            result = step.tool_result
            if result and result.name == "list_files" and result.ok:
                files = result.data.get("files", [])
                return [str(item) for item in files]
        return []

    def unchanged_read_only_observation(
        self,
        registry: ToolRegistry,
        workspace: Path,
        *,
        equivalent_threshold: int = NO_PROGRESS_EQUIVALENT_OBSERVATIONS,
        semantic_redundant_threshold: int = NO_PROGRESS_SEMANTIC_REDUNDANT_CALLS,
    ) -> NoProgressSignal | None:
        """Detect repeated read-only calls that add no new information."""
        if len(self.steps) < 2:
            return None
        latest = self.steps[-1]
        latest_call = latest.tool_call
        latest_result = latest.tool_result
        if latest_call is None or latest_result is None:
            return None
        if not latest_result.ok and _is_review_denial(latest_result.data):
            return None
        latest_tool = registry.get(latest_call.name)
        if latest_call.name == "run_tests" or not latest_tool.metadata.is_read_only:
            return None

        semantic_signal = self._unchanged_list_files_observation(
            workspace,
            semantic_redundant_threshold=semantic_redundant_threshold,
        )
        if semantic_signal is not None:
            return semantic_signal

        latest_call_fingerprint = self._call_fingerprint(
            registry,
            workspace,
            latest,
        )
        latest_observation_fingerprint = self._observation_fingerprint(latest)
        equivalent_observations = 1
        for prior in reversed(self.steps[:-1]):
            prior_call = prior.tool_call
            prior_result = prior.tool_result
            if prior_call is None:
                continue
            prior_tool = registry.get(prior_call.name)
            if not prior_tool.metadata.is_read_only:
                break
            if (
                prior_call.name != latest_call.name
                or prior_result is None
                or (
                    not prior_result.ok
                    and _is_review_denial(prior_result.data)
                )
            ):
                continue
            if self._call_fingerprint(registry, workspace, prior) != (
                latest_call_fingerprint
            ):
                continue
            if self._observation_fingerprint(prior) != (
                latest_observation_fingerprint
            ):
                continue
            equivalent_observations += 1
            if equivalent_observations >= equivalent_threshold:
                return NoProgressSignal(
                    tool_name=latest_call.name,
                    prior_step=prior.index,
                    current_step=latest.index,
                    call_fingerprint=latest_call_fingerprint,
                    observation_fingerprint=latest_observation_fingerprint,
                )
        return None

    def _unchanged_list_files_observation(
        self,
        workspace: Path,
        *,
        semantic_redundant_threshold: int = NO_PROGRESS_SEMANTIC_REDUNDANT_CALLS,
    ) -> NoProgressSignal | None:
        latest = self.steps[-1]
        latest_call = latest.tool_call
        latest_result = latest.tool_result
        if (
            latest_call is None
            or latest_call.name != "list_files"
            or latest_result is None
            or not latest_result.ok
        ):
            return None
        latest_files = _listed_files(latest_result)
        if latest_files is None:
            return None
        latest_path = _normalize_workspace_path(
            workspace,
            str(latest_call.arguments.get("path", ".")),
        )

        observations: list[tuple[AgentStep, set[str]]] = []
        for step in self.steps:
            call = step.tool_call
            result = step.tool_result
            if (
                call is None
                or call.name != "list_files"
                or result is None
                or not result.ok
            ):
                continue
            files = _listed_files(result)
            if files is None:
                continue
            path = _normalize_workspace_path(
                workspace,
                str(call.arguments.get("path", ".")),
            )
            if path == latest_path:
                observations.append((step, files))

        if len(observations) < semantic_redundant_threshold + 1:
            return None

        first_step, first_files = observations[0]
        observed_files = set(first_files)
        frontier_step = first_step.index
        redundant_calls = 0
        for step, files in observations[1:]:
            new_files = files.difference(observed_files)
            if new_files:
                observed_files.update(files)
                frontier_step = step.index
                redundant_calls = 0
            else:
                redundant_calls += 1

        if redundant_calls < semantic_redundant_threshold:
            return None
        return NoProgressSignal(
            tool_name="list_files",
            prior_step=frontier_step,
            current_step=latest.index,
            call_fingerprint=_fingerprint(
                {"tool": "list_files", "path": latest_path}
            ),
            observation_fingerprint=_fingerprint(
                {
                    "path": latest_path,
                    "files": sorted(observed_files),
                }
            ),
        )

    @staticmethod
    def _call_fingerprint(
        registry: ToolRegistry,
        workspace: Path,
        step: AgentStep,
    ) -> str:
        call = step.tool_call
        if call is None:
            return ""
        tool = registry.get(call.name)
        arguments = tool.args_schema(**call.arguments).model_dump(mode="json")
        for key in ("path", "cwd"):
            value = arguments.get(key)
            if isinstance(value, str):
                arguments[key] = _normalize_workspace_path(workspace, value)
        return _fingerprint({"tool": call.name, "arguments": arguments})

    @staticmethod
    def _observation_fingerprint(step: AgentStep) -> str:
        result = step.tool_result
        if result is None:
            return ""
        raw_content_fingerprint = result.data.get("raw_content_fingerprint")
        if raw_content_fingerprint:
            content = f"raw:{raw_content_fingerprint}"
        else:
            content = result.compressed_observation or result.content
            content = ARTIFACT_ID_RE.sub("<artifact>", content)
        return _fingerprint(
            {
                "ok": result.ok,
                "error": result.error,
                "content": content,
                "data": _stable_observation_data(result.data),
            }
        )


def _normalize_workspace_path(workspace: Path, value: str) -> str:
    root = workspace.expanduser().resolve()
    candidate = Path(value).expanduser()
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    try:
        relative = resolved.relative_to(root)
    except ValueError:
        return str(resolved)
    normalized = relative.as_posix()
    return normalized if normalized != "." else "."


def _listed_files(result: ToolResult) -> set[str] | None:
    files = result.data.get("files")
    if not isinstance(files, list) or not all(
        isinstance(item, str) for item in files
    ):
        return None
    return set(files)


def _stable_observation_data(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _stable_observation_data(item)
            for key, item in value.items()
            if str(key) not in VOLATILE_OBSERVATION_KEYS
        }
    if isinstance(value, list):
        return [_stable_observation_data(item) for item in value]
    return value


def _is_review_denial(data: dict[str, Any]) -> bool:
    return "permission" in data or "collaboration" in data


def _fingerprint(value: object) -> str:
    serialized = json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
