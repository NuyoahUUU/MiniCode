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
HIGH_PRIORITY_LINE_RE = re.compile(
    r"(must\b|must not\b|do not\b|don't\b|never\b|only\b|current\b|latest\b|"
    r"correction\b|constraint\b|goal\b|blocker\b|next action\b|required evidence\b|"
    r"branch\s*=|commit\b|禁止|不得|不要|只能|必须|当前|最新|纠正|约束|目标|阻塞|下一步)",
    re.IGNORECASE,
)
STALE_LINE_RE = re.compile(
    r"(^|\b)(earlier|previous|obsolete|stale|superseded)(\b|:)|旧状态|此前|已废弃",
    re.IGNORECASE,
)
SOURCE_REFERENCE_RE = re.compile(r"\bartifact_ref:\s*\S+", re.IGNORECASE)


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
        raw_bytes = len(result.content.encode("utf-8"))
        compressed_bytes = len(compressed.encode("utf-8"))
        used_compression = compressed_bytes < raw_bytes
        observation = compressed if used_compression else result.content

        data = dict(result.data)
        data.update(
            {
                "artifact_id": artifact.id,
                "raw_chars": len(result.content),
                "raw_lines": len(result.content.splitlines()),
                "compressed": used_compression,
                "raw_content_fingerprint": raw_content_fingerprint,
            }
        )
        return ToolResult(
            name=result.name,
            ok=result.ok,
            content=observation,
            data=data,
            error=observation if not result.ok else None,
            raw_output_artifact_id=artifact.id,
            compressed_observation=observation,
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
        lines = self._deduplicate_lines(result.content.splitlines())
        priority_lines = self._priority_lines(lines)
        key_lines = self._key_lines(lines)
        head = lines[:8]
        tail = lines[-8:] if len(lines) > 8 else []
        parts = [
            "[compressed observation]",
            f"tool: {result.name}",
            f"raw_output_artifact_id: {artifact_id}",
        ]
        selected = self._ordered_unique(priority_lines, key_lines)
        if not selected:
            selected = self._ordered_unique(head, tail)
        if selected:
            parts.append("retained_evidence:")
            parts.extend(selected)
        else:
            parts.append(f"summary: {summary}")
        compressed = "\n".join(parts)
        return self._truncate_utf8(compressed, self.max_observation_chars)

    @staticmethod
    def _key_lines(lines: list[str], limit: int = 20) -> list[str]:
        selected: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if KEY_LINE_RE.search(stripped):
                selected.append(stripped[:220])
            if len(selected) >= limit:
                break
        return selected

    @staticmethod
    def _deduplicate_lines(lines: list[str]) -> list[str]:
        selected: list[str] = []
        seen: set[str] = set()
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            identity = " ".join(stripped.casefold().split())
            if identity in seen:
                continue
            seen.add(identity)
            selected.append(stripped)
        return selected

    @staticmethod
    def _priority_lines(lines: list[str], limit: int = 32) -> list[str]:
        selected: list[str] = []
        for line in reversed(lines):
            if STALE_LINE_RE.search(line):
                continue
            if HIGH_PRIORITY_LINE_RE.search(line) or SOURCE_REFERENCE_RE.search(line):
                selected.append(line[:500])
            if len(selected) >= limit:
                break
        selected.reverse()
        return selected

    @staticmethod
    def _ordered_unique(*groups: list[str]) -> list[str]:
        selected: list[str] = []
        seen: set[str] = set()
        for group in groups:
            for line in group:
                if STALE_LINE_RE.search(line):
                    continue
                identity = " ".join(line.casefold().split())
                if not identity or identity in seen:
                    continue
                seen.add(identity)
                selected.append(line)
        return selected

    @staticmethod
    def _truncate_utf8(value: str, max_bytes: int) -> str:
        encoded = value.encode("utf-8")
        if len(encoded) <= max_bytes:
            return value
        marker = "\n... compressed ..."
        marker_bytes = marker.encode("utf-8")
        if max_bytes <= len(marker_bytes):
            return encoded[:max_bytes].decode("utf-8", errors="ignore")
        body = encoded[: max_bytes - len(marker_bytes)].decode(
            "utf-8", errors="ignore"
        )
        return body + marker
