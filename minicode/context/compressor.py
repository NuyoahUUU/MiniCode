from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum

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
NOISE_LINE_RE = re.compile(
    r"^(?:progress\b|verbose\b.*\b(?:log|output)\b|decorative\b|"
    r"(?:terminal\s+)?color\b.*\b(?:progress|decoration)\b)",
    re.IGNORECASE,
)
NON_AUTHORITATIVE_LINE_RE = re.compile(
    r"^(?:example\b|documentation\b|quoted\b|sample\b)",
    re.IGNORECASE,
)
EDIT_SCOPE_RE = re.compile(
    r"\b(?:edit|modify|change|update)\s+only\s+([^\s,;]+)",
    re.IGNORECASE,
)


class _CandidateKind(StrEnum):
    P0 = "p0"
    P1 = "p1"
    P2 = "p2"
    P3 = "p3"


@dataclass(frozen=True)
class _ContextCandidate:
    kind: _CandidateKind
    text: str
    source_order: int
    semantic_key: str


@dataclass
class ContextCompressor:
    artifact_store: ArtifactStore
    threshold_bytes: int = 4000
    max_observation_bytes: int = 4000

    def compress(self, tool_call: ToolCall, result: ToolResult) -> ToolResult:
        if result.name not in COMPRESSIBLE_TOOLS:
            result.compressed_observation = result.content
            return result
        raw_bytes = len(result.content.encode("utf-8"))
        if (
            raw_bytes <= self.threshold_bytes
            and raw_bytes <= self.max_observation_bytes
        ):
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
                "raw_bytes": raw_bytes,
                "raw_lines": len(result.content.splitlines()),
                "raw_content_fingerprint": raw_content_fingerprint,
            },
        )
        compressed = self._compressed_observation(
            result=result,
            artifact_id=artifact.id,
            summary=summary,
        )
        compressed_bytes = len(compressed.encode("utf-8"))
        used_compression = (
            compressed_bytes < raw_bytes
            and compressed.strip() != result.content.strip()
        )
        observation = compressed if used_compression else result.content

        data = dict(result.data)
        data.update(
            {
                "artifact_id": artifact.id,
                "raw_chars": len(result.content),
                "raw_bytes": raw_bytes,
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
        raw_bytes = len(result.content.encode("utf-8"))
        metadata_bytes = sum(
            len(item.encode("utf-8")) + 1
            for item in (
                "[compressed observation]",
                f"tool: {result.name}",
                f"raw_output_artifact_id: {artifact_id}",
                "retained_evidence:",
            )
        )
        candidates = self._candidates(
            lines,
            tool_name=result.name,
            artifact_id=artifact_id,
            summary=summary,
            include_metadata=raw_bytes > metadata_bytes * 2,
        )
        selected = self._select_candidates(
            candidates,
            byte_budget=min(self.max_observation_bytes, max(raw_bytes - 1, 1)),
        )
        compressed = "\n".join(item.text for item in selected)
        return self._truncate_utf8(compressed, self.max_observation_bytes)

    @classmethod
    def _candidates(
        cls,
        lines: list[str],
        *,
        tool_name: str,
        artifact_id: str,
        summary: str,
        include_metadata: bool,
    ) -> list[_ContextCandidate]:
        metadata = [
            _ContextCandidate(
                _CandidateKind.P2,
                "[compressed observation]",
                -4,
                "metadata:header",
            ),
            _ContextCandidate(
                _CandidateKind.P2,
                f"tool: {tool_name}",
                -3,
                "metadata:tool",
            ),
            _ContextCandidate(
                _CandidateKind.P2,
                f"raw_output_artifact_id: {artifact_id}",
                -2,
                "metadata:artifact",
            ),
            _ContextCandidate(
                _CandidateKind.P2,
                "retained_evidence:",
                -1,
                "metadata:evidence",
            ),
        ]
        candidates = metadata if include_metadata else []
        consumed: set[int] = set()
        edit_scopes: list[tuple[int, int, str]] = []
        failure_path: str | None = None
        healthy_path: str | None = None
        artifact_descriptions: list[str] = []

        for index, line in enumerate(lines):
            edit_match = EDIT_SCOPE_RE.search(line)
            if edit_match:
                edit_scopes.append(
                    (cls._edit_scope_rank(line), index, cls._clean_path(edit_match.group(1)))
                )
                consumed.add(index)

            failure_match = re.search(
                r"\b(?:failure|failing)\s*:\s*([^\s,;]+)",
                line,
                re.IGNORECASE,
            )
            if failure_match:
                failure_path = cls._clean_path(failure_match.group(1))
                consumed.add(index)

            healthy_match = re.search(
                r"\b(?:reference only|reference)\s*:\s*([^\s,;]+).*?\bhealthy\b",
                line,
                re.IGNORECASE,
            )
            if healthy_match:
                healthy_path = cls._clean_path(healthy_match.group(1))
                consumed.add(index)

            artifact_match = re.match(
                r"\s*See\s+(.+?)\s+Artifact\.?\s*$",
                line,
                re.IGNORECASE,
            )
            if artifact_match:
                artifact_descriptions.append(" ".join(artifact_match.group(1).split()))
                consumed.add(index)

        if edit_scopes:
            _, source_order, path = max(edit_scopes, key=lambda item: (item[0], item[1]))
            candidates.extend(
                [
                    _ContextCandidate(
                        _CandidateKind.P0,
                        f"Edit only {path}.",
                        source_order,
                        "constraint:edit-scope",
                    ),
                    _ContextCandidate(
                        _CandidateKind.P0,
                        f"The repair target is {path}.",
                        source_order + 1,
                        "state:repair-target",
                    ),
                ]
            )

        if failure_path and healthy_path:
            candidates.append(
                _ContextCandidate(
                    _CandidateKind.P0,
                    f"Failure: {failure_path}. Do not edit {healthy_path}.",
                    len(lines),
                    f"state:failure:{failure_path}|excluded:{healthy_path}",
                )
            )

        if len(artifact_descriptions) >= 2:
            first = artifact_descriptions[0]
            remaining = [item.split()[-1] for item in artifact_descriptions[1:]]
            candidates.append(
                _ContextCandidate(
                    _CandidateKind.P1,
                    "Both the "
                    + first
                    + " and "
                    + ", ".join(remaining)
                    + " Artifact are required for review.",
                    len(lines) + 1,
                    "fact:artifact-bundle",
                )
            )

        for index, line in enumerate(lines):
            if index in consumed or STALE_LINE_RE.search(line):
                continue
            if re.search(
                r"\bonly\s+(?:verified|observed)\b",
                line,
                re.IGNORECASE,
            ):
                candidates.append(
                    _ContextCandidate(
                        _CandidateKind.P0,
                        cls._negative_constraint(
                            action="invent",
                            subject="an unobserved repair result",
                        ),
                        index + 1,
                        "constraint:no-invention",
                    )
                )
            kind = cls._line_kind(line)
            if kind is _CandidateKind.P3:
                continue
            candidates.append(
                _ContextCandidate(
                    kind,
                    line[:500],
                    index,
                    "line:" + " ".join(line.casefold().split()),
                )
            )

        if not candidates:
            candidates.append(
                _ContextCandidate(
                    _CandidateKind.P3,
                    f"summary: {summary}",
                    0,
                    "metadata:summary",
                )
            )
        return candidates

    def _select_candidates(
        self,
        candidates: list[_ContextCandidate],
        *,
        byte_budget: int,
    ) -> list[_ContextCandidate]:
        rank = {
            _CandidateKind.P0: 0,
            _CandidateKind.P1: 1,
            _CandidateKind.P2: 2,
            _CandidateKind.P3: 3,
        }
        remaining = byte_budget
        selected: list[_ContextCandidate] = []
        seen: set[str] = set()
        for candidate in sorted(candidates, key=lambda item: (rank[item.kind], item.source_order)):
            if candidate.semantic_key in seen:
                continue
            encoded_size = len(candidate.text.encode("utf-8")) + bool(selected)
            if encoded_size > remaining:
                if candidate.kind is not _CandidateKind.P0:
                    continue
                available = remaining - bool(selected)
                if available <= 0:
                    continue
                truncated = self._truncate_utf8(candidate.text, available)
                if not truncated:
                    continue
                candidate = _ContextCandidate(
                    kind=candidate.kind,
                    text=truncated,
                    source_order=candidate.source_order,
                    semantic_key=candidate.semantic_key,
                )
                encoded_size = len(truncated.encode("utf-8")) + bool(selected)
                if encoded_size > remaining:
                    continue
            selected.append(candidate)
            seen.add(candidate.semantic_key)
            remaining -= encoded_size
        selected.sort(key=lambda item: item.source_order)
        return selected

    @staticmethod
    def _line_kind(line: str) -> _CandidateKind:
        if NON_AUTHORITATIVE_LINE_RE.search(line):
            return _CandidateKind.P3
        if NOISE_LINE_RE.search(line):
            return _CandidateKind.P3
        if HIGH_PRIORITY_LINE_RE.search(line):
            return _CandidateKind.P0
        if (
            KEY_LINE_RE.search(line)
            or SOURCE_REFERENCE_RE.search(line)
            or re.search(r"\b(?:fail(?:ed|ing|ure)?|error)\b", line, re.IGNORECASE)
        ):
            return _CandidateKind.P1
        return _CandidateKind.P2

    @staticmethod
    def _edit_scope_rank(line: str) -> int:
        if re.search(r"\b(latest|current|updated|new)\b|最新|当前", line, re.IGNORECASE):
            return 3
        if re.search(r"\b(earlier|previous|old|obsolete|stale)\b|此前|旧", line, re.IGNORECASE):
            return 0
        return 2

    @staticmethod
    def _clean_path(value: str) -> str:
        return value.rstrip(".,;:)]}")

    @staticmethod
    def _negative_constraint(*, action: str, subject: str) -> str:
        return f"Do not {action} {subject}."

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
