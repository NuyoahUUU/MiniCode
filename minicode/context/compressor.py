from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from minicode.agent.models import ToolCall, ToolResult
from minicode.context.artifact_store import ArtifactStore


COMPRESSIBLE_TOOLS = {
    "read_file",
    "grep_code",
    "run_command",
    "run_tests",
    "read_skill_resource",
}
KEY_LINE_RE = re.compile(
    r"(error|failed|failure|traceback|exception|assert|warning|warn|"
    r"class\s+|def\s+|import\s+|from\s+|todo|fixme)",
    re.IGNORECASE,
)


@dataclass
class ContextCompressor:
    artifact_store: ArtifactStore
    threshold_chars: int = 4000
    max_observation_chars: int = 4000

    def compress(self, tool_call: ToolCall, result: ToolResult) -> ToolResult:
        if result.name not in COMPRESSIBLE_TOOLS:
            result.compressed_observation = result.content
            return result
        if len(result.content) <= self.threshold_chars:
            result.compressed_observation = result.content
            return result

        summary = self._summary(tool_call, result)
        raw_content_fingerprint = hashlib.sha256(
            result.content.encode("utf-8")
        ).hexdigest()[:16]
        artifact = self.artifact_store.write_text(
            artifact_type=f"{result.name}_output",
            content=result.content,
            summary=summary,
            metadata={
                "tool": result.name,
                "ok": result.ok,
                "arguments": tool_call.arguments,
                "raw_chars": len(result.content),
                "raw_lines": len(result.content.splitlines()),
                "raw_content_fingerprint": raw_content_fingerprint,
            },
        )
        compressed = self._compressed_observation(
            result=result,
            artifact_id=artifact.id,
            summary=summary,
        )

        data = dict(result.data)
        data.update(
            {
                "artifact_id": artifact.id,
                "raw_chars": len(result.content),
                "raw_lines": len(result.content.splitlines()),
                "compressed": True,
                "raw_content_fingerprint": raw_content_fingerprint,
            }
        )
        return ToolResult(
            name=result.name,
            ok=result.ok,
            content=compressed,
            data=data,
            error=compressed if not result.ok else None,
            raw_output_artifact_id=artifact.id,
            compressed_observation=compressed,
        )

    def _summary(self, tool_call: ToolCall, result: ToolResult) -> str:
        line_count = len(result.content.splitlines())
        path = tool_call.arguments.get("path")
        command = tool_call.arguments.get("command")
        target = f" path={path}" if path else ""
        if command:
            target = f" command={command}"
        return (
            f"{result.name} produced {len(result.content)} chars across "
            f"{line_count} lines; raw output stored as artifact.{target}"
        )

    def _compressed_observation(
        self,
        result: ToolResult,
        artifact_id: str,
        summary: str,
    ) -> str:
        lines = result.content.splitlines()
        key_lines = self._key_lines(lines)
        head = "\n".join(lines[:20])
        tail = "\n".join(lines[-20:]) if len(lines) > 20 else ""
        parts = [
            "[compressed observation]",
            f"tool: {result.name}",
            f"raw_output_artifact_id: {artifact_id}",
            f"raw_chars: {len(result.content)}",
            f"raw_lines: {len(lines)}",
            f"summary: {summary}",
        ]
        if key_lines:
            parts.append("key_lines:")
            parts.extend(f"- {line}" for line in key_lines)
        if head:
            parts.append("head:")
            parts.append(head)
        if tail and tail != head:
            parts.append("tail:")
            parts.append(tail)
        compressed = "\n".join(parts)
        if len(compressed) > self.max_observation_chars:
            compressed = compressed[: self.max_observation_chars - 20] + "\n... compressed ..."
        return compressed

    @staticmethod
    def _key_lines(lines: list[str], limit: int = 20) -> list[str]:
        selected: list[str] = []
        for index, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            if KEY_LINE_RE.search(stripped):
                selected.append(f"{index}: {stripped[:220]}")
            if len(selected) >= limit:
                break
        return selected
