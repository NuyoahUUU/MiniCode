from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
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
SOURCE_REFERENCE_LINE_RE = re.compile(
    r"^\s*artifact_ref:\s*(?P<reference>\S+)\s*$",
    re.IGNORECASE,
)
NOISE_LINE_RE = re.compile(
    r"^(?:progress\b|verbose\b.*\b(?:log|output)\b|decorative\b|"
    r"(?:terminal\s+)?color\b.*\b(?:progress|decoration)\b)",
    re.IGNORECASE,
)
NON_AUTHORITATIVE_LINE_RE = re.compile(
    r"^(?:example\b|documentation\b|quoted\b|sample\b)",
    re.IGNORECASE,
)
PATH_COMPONENT_PATTERN = r"[^\s/\\,;:!?。；，]+"
PATH_PATTERN = (
    rf"(?:[A-Za-z]:[\\/]|/)?{PATH_COMPONENT_PATTERN}"
    rf"(?:[\\/]{PATH_COMPONENT_PATTERN})+"
)
EDIT_SCOPE_RE = re.compile(
    rf"\b(?:(?:edit|modify|change|update)\s+only|"
    rf"only\s+(?:edit|modify|change|update))\s+(?P<path>{PATH_PATTERN})",
    re.IGNORECASE,
)
FAILURE_PATH_PATTERNS = (
    re.compile(
        rf"\b(?:failure|failing)\s*:\s*(?P<path>{PATH_PATTERN})",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bfailure\s+detected\s+in\s+(?P<path>{PATH_PATTERN})",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bthe\s+failing\s+(?:file|config|module|path)\s+is\s+"
        rf"(?P<path>{PATH_PATTERN})",
        re.IGNORECASE,
    ),
)
PROTECTED_PATH_PATTERNS = (
    re.compile(
        rf"\b(?:do\s+not|don't)\s+(?:edit|change|modify|update)\s+"
        rf"(?P<path>{PATH_PATTERN})",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bavoid\s+(?:editing|changing|modifying|updating)\s+"
        rf"(?P<path>{PATH_PATTERN})",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bkeep\s+(?P<path>{PATH_PATTERN})\s+unchanged\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\breference\s+only\s*:\s*(?P<path>{PATH_PATTERN}).*?\bhealthy\b",
        re.IGNORECASE,
    ),
)
BRANCH_STATE_PATTERNS = (
    re.compile(
        r"\b(?:current|latest|active)\s+(?:target\s+)?branch\s*"
        r"(?:is|:|=)\s*(?P<value>[A-Za-z0-9_./-]+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bthe\s+active\s+branch\s+is\s+"
        r"(?P<value>[A-Za-z0-9_./-]+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bthe\s+target\s+is\s+now\s+"
        r"(?P<value>[A-Za-z0-9_./-]+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:current|latest|previous|earlier)\s+"
        r"(?:state|correction)\s*:\s*(?:use\s+)?branch\s*=\s*"
        r"(?P<value>[A-Za-z0-9_./-]+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:当前|最新|此前|旧)(?:状态|纠正)?[^\n]*?分支\s*[=:]\s*"
        r"(?P<value>[A-Za-z0-9_./-]+)",
    ),
    re.compile(
        r"\bbranch\s*=\s*(?P<value>[A-Za-z0-9_./-]+)",
        re.IGNORECASE,
    ),
)


class _CandidateKind(StrEnum):
    P0 = "p0"
    P1 = "p1"
    P2 = "p2"
    P3 = "p3"


@dataclass(frozen=True)
class _ContextRelation:
    kind: str
    subject: str
    value: str

    def as_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "subject": self.subject,
            "value": self.value,
        }


@dataclass(frozen=True)
class _ContextCandidate:
    kind: _CandidateKind
    text: str
    source_order: int
    semantic_key: str
    relations: tuple[_ContextRelation, ...] = ()
    source_refs: tuple[str, ...] = ()
    required_source_refs: tuple[str, ...] = ()
    supersession_rank: int = 1
    complete: bool = True


@dataclass
class ContextCompressor:
    """Byte-bound one observation before model-token context selection.

    UTF-8 bytes are authoritative for the trigger, candidate accounting,
    atomic evidence bundles, truncation, and the returned observation payload.
    ContextBudgeter applies a separate estimated-token contract afterward.
    """

    artifact_store: ArtifactStore
    threshold_bytes: int = 4000
    max_observation_bytes: int = 4000
    observation_retention_ratio: float = 1.0

    def __post_init__(self) -> None:
        if not (0.0 < self.observation_retention_ratio <= 1.0):
            raise ValueError(
                "observation_retention_ratio must be in (0.0, 1.0]."
            )

    @property
    def effective_max_observation_bytes(self) -> int:
        if self.observation_retention_ratio >= 1.0:
            return self.max_observation_bytes
        return max(
            128,
            min(
                self.max_observation_bytes,
                int(round(self.max_observation_bytes * self.observation_retention_ratio)),
            ),
        )

    def compress(self, tool_call: ToolCall, result: ToolResult) -> ToolResult:
        if result.name not in COMPRESSIBLE_TOOLS:
            result.compressed_observation = result.content
            return result
        effective_max_bytes = self.effective_max_observation_bytes
        raw_bytes = len(result.content.encode("utf-8"))
        if (
            raw_bytes <= self.threshold_bytes
            and raw_bytes <= effective_max_bytes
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
        compressed, compression_metadata = self._compressed_observation(
            result=result,
            artifact_id=artifact.id,
            summary=summary,
        )
        compressed_bytes = len(compressed.encode("utf-8"))
        effective_max_bytes = self.effective_max_observation_bytes
        use_compressed = raw_bytes > effective_max_bytes or (
            compressed_bytes < raw_bytes
            and compressed.strip() != result.content.strip()
        )
        observation = compressed if use_compressed else result.content
        if result.content and not observation and effective_max_bytes > 0:
            observation = self._degradation_marker(effective_max_bytes)
            use_compressed = True
            compression_metadata["degraded"] = True
            compression_metadata["degradation_reason"] = "no_candidate_fit_byte_budget"

        data = dict(result.data)
        data.update(
            {
                "artifact_id": artifact.id,
                "raw_chars": len(result.content),
                "raw_bytes": raw_bytes,
                "raw_lines": len(result.content.splitlines()),
                "compressed": use_compressed,
                "raw_content_fingerprint": raw_content_fingerprint,
                "context_compression": compression_metadata,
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
    ) -> tuple[str, dict[str, object]]:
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
        effective_max_bytes = self.effective_max_observation_bytes
        selected, compression_metadata = self._select_candidates(
            candidates,
            byte_budget=min(effective_max_bytes, raw_bytes),
        )
        if not selected:
            compressed = self._degradation_marker(effective_max_bytes)
            compression_metadata["degraded"] = True
            if compression_metadata["degradation_reason"] is None:
                compression_metadata["degradation_reason"] = (
                    "no_candidate_fit_byte_budget"
                )
            return compressed, compression_metadata
        return "\n".join(item.text for item in selected), compression_metadata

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
        last_content_index: int | None = None
        last_line_kind = _CandidateKind.P3

        for index, line in enumerate(lines):
            source_match = SOURCE_REFERENCE_LINE_RE.fullmatch(line)
            if source_match:
                source_ref = cls._clean_path(source_match.group("reference"))
                if last_content_index is not None:
                    parent = candidates[last_content_index]
                    provenance_relations = tuple(
                        _ContextRelation(
                            "artifact_provenance",
                            relation.value,
                            source_ref,
                        )
                        for relation in parent.relations
                        if relation.kind == "artifact_description"
                    )
                    required_refs = (
                        parent.required_source_refs + (source_ref,)
                        if parent.kind is not _CandidateKind.P3
                        else parent.required_source_refs
                    )
                    candidates[last_content_index] = replace(
                        parent,
                        text=f"{parent.text}\n{line}",
                        relations=parent.relations
                        + (_ContextRelation("source_ref", "artifact", source_ref),)
                        + provenance_relations,
                        source_refs=parent.source_refs + (source_ref,),
                        required_source_refs=required_refs,
                    )
                else:
                    candidates.append(
                        _ContextCandidate(
                            kind=last_line_kind,
                            text=line,
                            source_order=index,
                            semantic_key=f"source:{source_ref}",
                            relations=(
                                _ContextRelation(
                                    "source_ref", "artifact", source_ref
                                ),
                            ),
                            source_refs=(source_ref,),
                        )
                    )
                continue

            relations = cls._extract_relations(line)
            kind = cls._line_kind(line, relations)
            last_line_kind = kind
            if kind is _CandidateKind.P3:
                last_content_index = None
                continue
            if STALE_LINE_RE.search(line) and not cls._has_supersedable_relation(
                relations
            ):
                last_content_index = None
                continue
            semantic_key = cls._semantic_key(line, relations)
            candidate = _ContextCandidate(
                kind=kind,
                text=line,
                source_order=index,
                semantic_key=semantic_key,
                relations=relations,
                supersession_rank=cls._authority_rank(line),
            )
            candidates.append(candidate)
            last_content_index = len(candidates) - 1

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
    ) -> tuple[list[_ContextCandidate], dict[str, object]]:
        rank = {
            _CandidateKind.P0: 0,
            _CandidateKind.P1: 1,
            _CandidateKind.P2: 2,
            _CandidateKind.P3: 3,
        }
        remaining = byte_budget
        selected: list[_ContextCandidate] = []
        seen: set[str] = set()
        resolved = self._resolve_supersessions(candidates)
        for candidate in sorted(
            resolved,
            key=lambda item: (rank[item.kind], item.source_order),
        ):
            if candidate.kind is _CandidateKind.P3:
                continue
            if candidate.semantic_key in seen:
                continue
            separator_bytes = 1 if selected else 0
            encoded_size = len(candidate.text.encode("utf-8")) + separator_bytes
            if encoded_size > remaining:
                if candidate.required_source_refs:
                    continue
                if candidate.kind is not _CandidateKind.P0:
                    continue
                available = remaining - separator_bytes
                if available <= 0:
                    continue
                truncated = self._truncate_utf8(candidate.text, available)
                if not truncated:
                    continue
                candidate = replace(candidate, text=truncated, complete=False)
                encoded_size = len(truncated.encode("utf-8")) + separator_bytes
                if encoded_size > remaining:
                    continue
            selected.append(candidate)
            seen.add(candidate.semantic_key)
            remaining -= encoded_size

        selected.sort(key=lambda item: item.source_order)
        selected_source_refs = tuple(
            source_ref
            for candidate in selected
            for source_ref in candidate.source_refs
        )
        required_source_refs = tuple(
            source_ref
            for candidate in resolved
            for source_ref in candidate.required_source_refs
        )
        dropped_required_refs = tuple(
            source_ref
            for source_ref in required_source_refs
            if source_ref not in selected_source_refs
        )
        relations = []
        seen_relations: set[tuple[str, str, str]] = set()
        for candidate in selected:
            if not candidate.complete:
                continue
            for relation in candidate.relations:
                identity = (relation.kind, relation.subject, relation.value)
                if identity in seen_relations:
                    continue
                seen_relations.add(identity)
                relations.append(relation.as_dict())
        authoritative_candidate_truncated = any(
            candidate.kind is _CandidateKind.P0 and not candidate.complete
            for candidate in selected
        )
        degraded = bool(dropped_required_refs) or authoritative_candidate_truncated
        degradation_reason = None
        if dropped_required_refs:
            degradation_reason = "required_provenance_exceeds_byte_budget"
        elif authoritative_candidate_truncated:
            degradation_reason = "authoritative_candidate_truncated"
        return selected, {
            "relations": relations,
            "retained_source_refs": list(selected_source_refs),
            "dropped_required_source_refs": list(dropped_required_refs),
            "degraded": degraded,
            "degradation_reason": degradation_reason,
            "byte_budget": byte_budget,
        }

    @classmethod
    def _resolve_supersessions(
        cls,
        candidates: list[_ContextCandidate],
    ) -> list[_ContextCandidate]:
        positions: dict[str, int] = {}
        resolved: list[_ContextCandidate] = []
        for candidate in candidates:
            if not cls._is_supersedable_key(candidate.semantic_key):
                resolved.append(candidate)
                continue
            position = positions.get(candidate.semantic_key)
            if position is None:
                positions[candidate.semantic_key] = len(resolved)
                resolved.append(candidate)
                continue
            previous = resolved[position]
            if (candidate.supersession_rank, candidate.source_order) >= (
                previous.supersession_rank,
                previous.source_order,
            ):
                resolved[position] = candidate
        return resolved

    @staticmethod
    def _is_supersedable_key(semantic_key: str) -> bool:
        return semantic_key.startswith("state:") or semantic_key == (
            "constraint:edit-target"
        )

    @staticmethod
    def _has_supersedable_relation(
        relations: tuple[_ContextRelation, ...],
    ) -> bool:
        return any(
            relation.kind in {"current_state", "edit_target"}
            for relation in relations
        )

    @classmethod
    def _extract_relations(cls, line: str) -> tuple[_ContextRelation, ...]:
        relations: list[_ContextRelation] = []
        edit_match = EDIT_SCOPE_RE.search(line)
        if edit_match:
            relations.append(
                _ContextRelation(
                    "edit_target",
                    "path",
                    cls._clean_path(edit_match.group("path")),
                )
            )
        for pattern in FAILURE_PATH_PATTERNS:
            match = pattern.search(line)
            if match:
                relations.append(
                    _ContextRelation(
                        "failure_path",
                        "path",
                        cls._clean_path(match.group("path")),
                    )
                )
                break
        for pattern in PROTECTED_PATH_PATTERNS:
            match = pattern.search(line)
            if match:
                relations.append(
                    _ContextRelation(
                        "protected_path",
                        "path",
                        cls._clean_path(match.group("path")),
                    )
                )
                break
        for pattern in BRANCH_STATE_PATTERNS:
            match = pattern.search(line)
            if match:
                relations.append(
                    _ContextRelation(
                        "current_state",
                        "branch",
                        cls._clean_path(match.group("value")),
                    )
                )
                break
        if re.search(r"\bonly\s+(?:verified|observed)\b", line, re.IGNORECASE):
            relations.append(
                _ContextRelation(
                    "no_invention",
                    "repair_result",
                    "unobserved",
                )
            )
        artifact_match = re.search(
            r"\bSee\s+(.+?)\s+Artifact\.?\s*$",
            line,
            re.IGNORECASE,
        )
        if artifact_match:
            relations.append(
                _ContextRelation(
                    "artifact_description",
                    "artifact",
                    " ".join(artifact_match.group(1).casefold().split()),
                )
            )
        return tuple(relations)

    @classmethod
    def _semantic_key(
        cls,
        line: str,
        relations: tuple[_ContextRelation, ...],
    ) -> str:
        state = next(
            (item for item in relations if item.kind == "current_state"),
            None,
        )
        if state is not None:
            return f"state:{state.subject}"
        if any(item.kind == "edit_target" for item in relations):
            return "constraint:edit-target"
        if relations:
            return "relations:" + "|".join(
                f"{item.kind}:{item.subject}:{item.value}" for item in relations
            )
        return "line:" + " ".join(line.casefold().split())

    @staticmethod
    def _line_kind(
        line: str,
        relations: tuple[_ContextRelation, ...],
    ) -> _CandidateKind:
        if NON_AUTHORITATIVE_LINE_RE.search(line):
            return _CandidateKind.P3
        if NOISE_LINE_RE.search(line):
            return _CandidateKind.P3
        if any(
            relation.kind
            in {"current_state", "edit_target", "protected_path", "no_invention"}
            for relation in relations
        ):
            return _CandidateKind.P0
        if HIGH_PRIORITY_LINE_RE.search(line):
            return _CandidateKind.P0
        if (
            KEY_LINE_RE.search(line)
            or SOURCE_REFERENCE_RE.search(line)
            or any(
                relation.kind in {"failure_path", "artifact_description"}
                for relation in relations
            )
        ):
            return _CandidateKind.P1
        return _CandidateKind.P2

    @staticmethod
    def _authority_rank(line: str) -> int:
        if re.search(
            r"\b(latest|updated|new)\b|\bnow\b|最新",
            line,
            re.IGNORECASE,
        ):
            return 3
        if re.search(
            r"\b(current|active)\b|当前",
            line,
            re.IGNORECASE,
        ):
            return 2
        if re.search(
            r"\b(earlier|previous|old|obsolete|stale)\b|此前|旧",
            line,
            re.IGNORECASE,
        ):
            return 0
        return 1

    @staticmethod
    def _clean_path(value: str) -> str:
        return value.rstrip(".,;:)]}")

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

    @classmethod
    def _truncate_utf8(cls, value: str, max_bytes: int) -> str:
        if max_bytes <= 0:
            return ""
        encoded = value.encode("utf-8")
        if len(encoded) <= max_bytes:
            return value
        marker = "\n... compressed ..."
        marker_bytes = marker.encode("utf-8")
        if max_bytes <= len(marker_bytes):
            body = encoded[:max_bytes].decode("utf-8", errors="ignore")
            return body or cls._degradation_marker(max_bytes)
        body = encoded[: max_bytes - len(marker_bytes)].decode(
            "utf-8", errors="ignore"
        )
        return body + marker

    @staticmethod
    def _degradation_marker(max_bytes: int) -> str:
        if max_bytes <= 0:
            return ""
        marker = "[context omitted]"
        return marker.encode("utf-8")[:max_bytes].decode("utf-8")
