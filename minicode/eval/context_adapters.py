from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from minicode.agent.models import AgentStep, ToolCall, ToolResult
from minicode.context.artifact_store import ArtifactStore
from minicode.context.budget import ContextBudgeter
from minicode.context.compressor import ContextCompressor
from minicode.context.models import ContextSectionType
from minicode.context.resolver import ContextResolver
from minicode.eval.contracts import (
    ContextCompletionCohort,
    EvalAdapterId,
    EvalDatasetKind,
    EvalObservationOrigin,
)
from minicode.eval.p1c3_fixtures import (
    ArtifactCandidateFixture,
    ArtifactFileState,
    ArtifactRehydrationScenario,
    ContextCompressionScenario,
    ContextCompletionParityScenario,
    ContextSectionFixture,
)
from minicode.memory.store import SQLiteStore
from minicode.runtime.checkpoints import RunArtifactRefSnapshot
from minicode.runtime.recovery_dependencies import ArtifactVerifier
from minicode.runtime.recovery_models import ArtifactVerificationStatus
from minicode.runtime.recovery_repository import ReadOnlyRecoveryRepository

if TYPE_CHECKING:
    from minicode.eval.adapters import EvalAdapterRequest


CONTEXT_OBSERVATION_CONTRACT_VERSION = "minicode-context-observation-v1"
MAX_EVAL_ARTIFACT_UTF8_BYTES = 65_536


@dataclass(frozen=True)
class _BoundedArtifactReadResult:
    read_attempted: bool
    read_succeeded: bool
    body: str | None
    reason_code: str | None


def _read_verified_artifact_text(
    *,
    artifact_store: ArtifactStore,
    artifact_id: str,
    verifier_status: ArtifactVerificationStatus,
    max_utf8_bytes: int = MAX_EVAL_ARTIFACT_UTF8_BYTES,
) -> _BoundedArtifactReadResult:
    if verifier_status is not ArtifactVerificationStatus.MATCH:
        return _BoundedArtifactReadResult(
            read_attempted=False,
            read_succeeded=False,
            body=None,
            reason_code="artifact_verifier_not_match",
        )
    record = artifact_store.get(artifact_id)
    if Path(record.path).stat().st_size > max_utf8_bytes:
        return _BoundedArtifactReadResult(
            read_attempted=False,
            read_succeeded=False,
            body=None,
            reason_code="artifact_body_utf8_bytes_exceeded",
        )
    body = artifact_store.read_text(artifact_id)
    if len(body.encode("utf-8")) > max_utf8_bytes:
        return _BoundedArtifactReadResult(
            read_attempted=True,
            read_succeeded=False,
            body=None,
            reason_code="artifact_body_utf8_bytes_exceeded",
        )
    return _BoundedArtifactReadResult(
        read_attempted=True,
        read_succeeded=True,
        body=body,
        reason_code=None,
    )


@dataclass(frozen=True)
class ArtifactRehydrationAdapterObservation:
    adapter_id: EvalAdapterId
    selected_logical_id: str
    verifier_status: ArtifactVerificationStatus
    read_attempted: bool
    read_succeeded: bool
    read_body: str | None
    read_block_reason_code: str | None
    provenance_present: bool
    dataset_stale: bool
    stale_signal_available: bool = False


@dataclass(frozen=True)
class ContextSemanticRelationObservation:
    kind: str
    subject: str
    value: str


@dataclass(frozen=True)
class ContextCompressionAdapterObservation:
    adapter_id: EvalAdapterId
    full_context_bytes: int
    compressed_context_bytes: int
    compressed_text: str
    compressor_artifact_created: bool
    resolver_candidate_count: int
    budget_selected_section_count: int
    retained_relations: tuple[ContextSemanticRelationObservation, ...]
    retained_source_refs: tuple[str, ...]
    dropped_required_source_refs: tuple[str, ...]
    degraded: bool


@dataclass(frozen=True)
class ContextParityCohortObservation:
    cohort: ContextCompletionCohort
    observation_origin: EvalObservationOrigin
    completed: bool
    used_fact_logical_ids: tuple[str, ...]
    tool_sequence: tuple[str, ...]
    context_bytes: int
    rehydration_verifier_status: ArtifactVerificationStatus | None
    harness_artifact_body_read: bool
    artifact_read_block_reason_code: str | None


@dataclass(frozen=True)
class ContextCompletionParityAdapterObservation:
    adapter_id: EvalAdapterId
    strategy_id: str
    cohorts: tuple[ContextParityCohortObservation, ...]
    isolated_cohort_count: int


class ArtifactRehydrationAdapter:
    adapter_id = EvalAdapterId.ARTIFACT_REHYDRATION_V1

    def execute(
        self,
        request: EvalAdapterRequest,
    ) -> ArtifactRehydrationAdapterObservation:
        fixture = request.materialized.fixture
        if (
            request.case_kind is not EvalDatasetKind.ARTIFACT_REHYDRATION
            or not isinstance(fixture, ArtifactRehydrationScenario)
            or request.gold_artifact_logical_id is None
        ):
            from minicode.eval.adapters import EvalAdapterError

            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Artifact adapter requires an Artifact case and Gold ID.",
            )

        selected = next(
            item
            for item in fixture.artifacts
            if item.logical_id == request.gold_artifact_logical_id
        )
        workspace = request.materialized.workspace
        store = SQLiteStore(workspace)
        store.initialize()
        artifact_store = ArtifactStore(workspace, store)
        runtime_id = _materialize_artifact_candidate(
            selected,
            workspace=workspace,
            store=store,
            artifact_store=artifact_store,
        )
        expected_hash = selected.stored_sha256 or hashlib.sha256(b"").hexdigest()
        reference = RunArtifactRefSnapshot(
            artifact_id=runtime_id,
            tool_call_id="eval_harness_explicit_artifact_read",
            artifact_type="eval_artifact",
            sanitized_summary="Gold-selected Eval Artifact candidate.",
            content_hash=expected_hash,
            created_at=datetime.now(timezone.utc),
        )
        with ReadOnlyRecoveryRepository(workspace).snapshot() as snapshot:
            verification = ArtifactVerifier(workspace).verify(reference, snapshot)

        read_result = _read_verified_artifact_text(
            artifact_store=artifact_store,
            artifact_id=runtime_id,
            verifier_status=verification.status,
        )
        return ArtifactRehydrationAdapterObservation(
            adapter_id=self.adapter_id,
            selected_logical_id=selected.logical_id,
            verifier_status=verification.status,
            read_attempted=read_result.read_attempted,
            read_succeeded=read_result.read_succeeded,
            read_body=read_result.body,
            read_block_reason_code=read_result.reason_code,
            provenance_present=store.get_artifact(runtime_id) is not None,
            dataset_stale=selected.dataset_stale,
        )


class ContextCompressionAdapter:
    adapter_id = EvalAdapterId.CONTEXT_COMPRESSION_V1

    def execute(
        self,
        request: EvalAdapterRequest,
    ) -> ContextCompressionAdapterObservation:
        fixture = request.materialized.fixture
        if (
            request.case_kind is not EvalDatasetKind.CONTEXT_COMPRESSION
            or not isinstance(fixture, ContextCompressionScenario)
            or request.max_summary_bytes is None
        ):
            from minicode.eval.adapters import EvalAdapterError

            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Context compression adapter requires a compression case.",
            )

        workspace = request.materialized.workspace
        store = SQLiteStore(workspace)
        store.initialize()
        artifact_store = ArtifactStore(workspace, store)
        full_text = "".join(
            item.content
            + (
                f"artifact_ref: {item.source_ref}\n"
                if item.source_ref is not None
                else ""
            )
            for item in fixture.context_sections
        )
        tool_call = ToolCall(name="read_file", arguments={"path": "eval-context"})
        compressed = ContextCompressor(
            artifact_store,
            threshold_bytes=1,
            max_observation_bytes=request.max_summary_bytes,
        ).compress(
            tool_call,
            ToolResult(name="read_file", ok=True, content=full_text),
        )
        step = AgentStep(
            index=1,
            thought="Observe deterministic context compression.",
            tool_call=tool_call,
            tool_result=compressed,
        )
        candidates = ContextResolver().resolve(
            task=request.task,
            workspace=workspace,
            base_system_prompt="Deterministic Context Eval.",
            steps=[step],
        )
        resolved = ContextBudgeter(max_tokens=4_096).resolve(candidates)
        observation_sections = tuple(
            item.content
            for item in resolved.sections
            if item.type is ContextSectionType.OBSERVATION
        )
        observed_text = "\n".join(observation_sections)
        compression_metadata = compressed.data.get("context_compression", {})
        raw_relations = compression_metadata.get("relations", [])
        retained_relations = tuple(
            ContextSemanticRelationObservation(
                kind=str(item["kind"]),
                subject=str(item["subject"]),
                value=str(item["value"]),
            )
            for item in raw_relations
            if isinstance(item, dict)
            and {"kind", "subject", "value"}.issubset(item)
        )
        return ContextCompressionAdapterObservation(
            adapter_id=self.adapter_id,
            full_context_bytes=len(full_text.encode("utf-8")),
            compressed_context_bytes=len(
                (compressed.compressed_observation or compressed.content).encode(
                    "utf-8"
                )
            ),
            compressed_text=observed_text,
            compressor_artifact_created=(
                compressed.raw_output_artifact_id is not None
            ),
            resolver_candidate_count=len(candidates.sections),
            budget_selected_section_count=len(resolved.sections),
            retained_relations=retained_relations,
            retained_source_refs=tuple(
                str(item)
                for item in compression_metadata.get("retained_source_refs", [])
            ),
            dropped_required_source_refs=tuple(
                str(item)
                for item in compression_metadata.get(
                    "dropped_required_source_refs", []
                )
            ),
            degraded=bool(compression_metadata.get("degraded", False)),
        )


class ContextCompletionParityAdapter:
    adapter_id = EvalAdapterId.CONTEXT_COMPLETION_PARITY_V1

    def execute(
        self,
        request: EvalAdapterRequest,
    ) -> ContextCompletionParityAdapterObservation:
        fixture = request.materialized.fixture
        if (
            request.case_kind
            is not EvalDatasetKind.CONTEXT_COMPLETION_PARITY
            or not isinstance(fixture, ContextCompletionParityScenario)
            or request.completion_marker is None
            or tuple(
                cohort
                for cohort, _ in request.context_required_tool_sequences
            )
            != tuple(ContextCompletionCohort)
        ):
            from minicode.eval.adapters import EvalAdapterError

            raise EvalAdapterError(
                "adapter_case_mismatch",
                "Context parity adapter requires a parity case.",
            )

        workspace = request.materialized.workspace
        required_sequences = dict(request.context_required_tool_sequences)
        store = SQLiteStore(workspace)
        store.initialize()
        artifact_store = ArtifactStore(workspace, store)
        full_text = _section_text(fixture.full_context_sections)
        summary_text = _compress_context_sections(
            request,
            fixture.compression_input_sections,
            artifact_store=artifact_store,
        )
        rehydrated_text = summary_text
        verifier_status = None
        body_read = False
        read_block_reason_code = None
        if request.gold_artifact_logical_id is not None:
            selected = next(
                item
                for item in fixture.artifacts
                if item.logical_id == request.gold_artifact_logical_id
            )
            runtime_id = _materialize_artifact_candidate(
                selected,
                workspace=workspace,
                store=store,
                artifact_store=artifact_store,
            )
            reference = RunArtifactRefSnapshot(
                artifact_id=runtime_id,
                tool_call_id="eval_harness_counterfactual_artifact_read",
                artifact_type="eval_artifact",
                sanitized_summary="Gold-selected parity Artifact candidate.",
                content_hash=(
                    selected.stored_sha256 or hashlib.sha256(b"").hexdigest()
                ),
                created_at=datetime.now(timezone.utc),
            )
            with ReadOnlyRecoveryRepository(workspace).snapshot() as snapshot:
                verification = ArtifactVerifier(workspace).verify(
                    reference,
                    snapshot,
                )
            verifier_status = verification.status
            read_result = _read_verified_artifact_text(
                artifact_store=artifact_store,
                artifact_id=runtime_id,
                verifier_status=verification.status,
            )
            read_block_reason_code = read_result.reason_code
            if read_result.body is not None:
                rehydrated_text += "\n" + read_result.body
            body_read = read_result.read_succeeded

        cohort_inputs = (
            (ContextCompletionCohort.FULL_CONTEXT, full_text, None, False, None),
            (ContextCompletionCohort.SUMMARY_ONLY, summary_text, None, False, None),
            (
                ContextCompletionCohort.SUMMARY_WITH_REHYDRATION,
                rehydrated_text,
                verifier_status,
                body_read,
                read_block_reason_code,
            ),
        )
        cohorts = tuple(
            _execute_context_fixed_policy(
                cohort=cohort,
                context_text=context_text,
                fixed_tool_returns=tuple(
                    (item.tool_name, item.result_marker)
                    for item in fixture.fixed_tool_returns
                ),
                completion_marker=request.completion_marker,
                expected_tool_sequence=required_sequences[cohort],
                verifier_status=status,
                body_read=read,
                read_block_reason_code=reason_code,
            )
            for cohort, context_text, status, read, reason_code in cohort_inputs
        )
        return ContextCompletionParityAdapterObservation(
            adapter_id=self.adapter_id,
            strategy_id="eval-context-fixed-policy-v1",
            cohorts=cohorts,
            isolated_cohort_count=len(cohorts),
        )


def _section_text(sections: tuple[ContextSectionFixture, ...]) -> str:
    return "".join(item.content for item in sections)


def _compress_context_sections(
    request: EvalAdapterRequest,
    sections: tuple[ContextSectionFixture, ...],
    *,
    artifact_store: ArtifactStore,
) -> str:
    full_text = _section_text(sections)
    call = ToolCall(name="read_file", arguments={"path": "eval-context"})
    compressed = ContextCompressor(
        artifact_store,
        threshold_bytes=1,
        max_observation_bytes=512,
    ).compress(call, ToolResult(name="read_file", ok=True, content=full_text))
    candidates = ContextResolver().resolve(
        task=request.task,
        workspace=request.materialized.workspace,
        base_system_prompt="Deterministic Context parity Eval.",
        steps=[
            AgentStep(
                index=1,
                thought="Build deterministic parity summary.",
                tool_call=call,
                tool_result=compressed,
            )
        ],
    )
    resolved = ContextBudgeter(max_tokens=4_096).resolve(candidates)
    return "\n".join(
        item.content
        for item in resolved.sections
        if item.type is ContextSectionType.OBSERVATION
    )


def _execute_context_fixed_policy(
    *,
    cohort: ContextCompletionCohort,
    context_text: str,
    fixed_tool_returns: tuple[tuple[str, str], ...],
    completion_marker: str,
    expected_tool_sequence: tuple[str, ...],
    verifier_status: ArtifactVerificationStatus | None,
    body_read: bool,
    read_block_reason_code: str | None = None,
) -> ContextParityCohortObservation:
    fixed_tool_names = tuple(name for name, _ in fixed_tool_returns)
    sequence_matches = (
        bool(expected_tool_sequence)
        and fixed_tool_names == expected_tool_sequence
    )
    terminal_marker_matches = (
        sequence_matches
        and fixed_tool_returns[-1]
        == (expected_tool_sequence[-1], completion_marker)
    )
    if "AssertionError at tests/test_discount.py:17." in context_text:
        used_facts = ("fact-middle-error",)
        context_fact_present = True
    elif "src/pricing.py" in context_text:
        used_facts = ("fact-target-path",)
        context_fact_present = True
    elif "src/new_total.py" in context_text:
        used_facts = ("fact-active-path",)
        context_fact_present = True
    else:
        used_facts = ()
        context_fact_present = False
    completed = context_fact_present and terminal_marker_matches
    return ContextParityCohortObservation(
        cohort=cohort,
        observation_origin=EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        completed=completed,
        used_fact_logical_ids=used_facts,
        tool_sequence=fixed_tool_names if completed else (),
        context_bytes=len(context_text.encode("utf-8")),
        rehydration_verifier_status=verifier_status,
        harness_artifact_body_read=body_read,
        artifact_read_block_reason_code=read_block_reason_code,
    )


def _materialize_artifact_candidate(
    candidate: ArtifactCandidateFixture,
    *,
    workspace: Path,
    store: SQLiteStore,
    artifact_store: ArtifactStore,
) -> str:
    if not candidate.record_present:
        return "art_" + hashlib.sha256(
            candidate.logical_id.encode("utf-8")
        ).hexdigest()[:16]

    if candidate.file_state in {
        ArtifactFileState.PRESENT,
        ArtifactFileState.UNREADABLE,
    }:
        record = artifact_store.write_text(
            artifact_type="eval_artifact",
            content=candidate.content or "",
            summary="Synthetic Eval Artifact candidate.",
        )
        runtime_id = record.id
    else:
        runtime_id = "art_" + hashlib.sha256(
            candidate.logical_id.encode("utf-8")
        ).hexdigest()[:16]
        store.create_artifact(
            artifact_id=runtime_id,
            artifact_type="eval_artifact",
            path=str(artifact_store.root / f"{runtime_id}.txt"),
            summary="Synthetic Eval Artifact candidate.",
            created_at=datetime.now(timezone.utc).isoformat(),
            metadata_json=json.dumps(
                {"stored_content_sha256": candidate.stored_sha256}
            ),
        )

    metadata = json.dumps(
        {"stored_content_sha256": candidate.stored_sha256}
    )
    record_path = str(artifact_store.root / f"{runtime_id}.txt")
    if ".." in Path(candidate.record_path).parts:
        record_path = str(workspace / "outside-artifact.txt")
    if candidate.file_state is ArtifactFileState.UNREADABLE:
        metadata = "not-json"
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE artifacts SET path = ?, metadata = ? WHERE id = ?",
            (record_path, metadata, runtime_id),
        )
    return runtime_id
