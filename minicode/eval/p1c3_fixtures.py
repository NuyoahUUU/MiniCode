from __future__ import annotations

import json
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Literal, TypeAlias

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)

from minicode.eval.contracts import (
    ArtifactRehydrationEvalCase,
    ContextCompletionParityEvalCase,
    ContextCompressionEvalCase,
    MemoryDownstreamEvalCase,
    MemoryExtractionEvalCase,
    MemoryRetrievalEvalCase,
)
from minicode.eval.dataset_loader import LoadedEvalDataset


_IDENTIFIER_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"


class P1C3FixtureError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class _FixtureModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _safe_workspace_path(value: str) -> str:
    if not value or len(value) > 512 or "\\" in value:
        raise ValueError("Synthetic workspace paths must be bounded POSIX paths.")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("Synthetic workspace paths must remain relative.")
    lowered = tuple(part.lower() for part in path.parts)
    if any(part in {".git", ".minicode", ".ssh"} for part in lowered):
        raise ValueError("Synthetic workspace paths must avoid control directories.")
    return path.as_posix()


def _bounded_utf8_content(value: str | None) -> str | None:
    if value is not None and len(value.encode("utf-8")) > 65_536:
        raise ValueError("Synthetic fixture content exceeds 65,536 UTF-8 bytes.")
    return value


class SyntheticWorkspaceFile(_FixtureModel):
    relative_path: str = Field(max_length=512)
    content: str = Field(max_length=65_536)

    _validate_relative_path = field_validator("relative_path")(
        _safe_workspace_path
    )
    _validate_content_bytes = field_validator("content")(_bounded_utf8_content)


class MemoryRecordFixture(_FixtureModel):
    logical_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    text: str = Field(min_length=1, max_length=8_192)
    source_skill: str = Field(pattern=_IDENTIFIER_PATTERN)
    dataset_expired: StrictBool


class MemoryRetrievalScenario(_FixtureModel):
    case_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    workspace_files: tuple[SyntheticWorkspaceFile, ...] = Field(max_length=64)
    records: tuple[MemoryRecordFixture, ...] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def _validate_identity(self) -> "MemoryRetrievalScenario":
        _require_unique(
            tuple(item.relative_path for item in self.workspace_files),
            "workspace file paths",
        )
        _require_unique(
            tuple(item.logical_id for item in self.records),
            "Memory record logical IDs",
        )
        return self


class MemoryRetrievalScenarioCatalog(_FixtureModel):
    fixture_schema_version: Literal[1] = 1
    scenario_kind: Literal["MEMORY_RETRIEVAL"]
    scenarios: tuple[MemoryRetrievalScenario, ...] = Field(
        min_length=1,
        max_length=1_000,
    )

    @model_validator(mode="after")
    def _validate_cases(self) -> "MemoryRetrievalScenarioCatalog":
        _require_unique(
            tuple(item.case_id for item in self.scenarios),
            "fixture scenario case IDs",
        )
        return self


class MemoryExtractionStepFixture(_FixtureModel):
    step_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    tool_name: str = Field(min_length=1, max_length=128)
    outcome: Literal["SUCCEEDED", "FAILED"]
    summary: str = Field(min_length=1, max_length=8_192)


class MemoryExtractionScenario(_FixtureModel):
    case_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    workspace_files: tuple[SyntheticWorkspaceFile, ...] = Field(max_length=64)
    source_trace_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    agent_steps: tuple[MemoryExtractionStepFixture, ...] = Field(
        min_length=1,
        max_length=64,
    )

    @model_validator(mode="after")
    def _validate_identity(self) -> "MemoryExtractionScenario":
        _validate_workspace_files(self.workspace_files)
        _require_unique(
            tuple(item.step_id for item in self.agent_steps),
            "Agent step logical IDs",
        )
        return self


class MemoryExtractionScenarioCatalog(_FixtureModel):
    fixture_schema_version: Literal[1] = 1
    scenario_kind: Literal["MEMORY_EXTRACTION"]
    scenarios: tuple[MemoryExtractionScenario, ...] = Field(
        min_length=1,
        max_length=1_000,
    )

    @model_validator(mode="after")
    def _validate_cases(self) -> "MemoryExtractionScenarioCatalog":
        _validate_scenario_ids(self.scenarios)
        return self


class FixedToolReturnFixture(_FixtureModel):
    tool_name: str = Field(min_length=1, max_length=128)
    result_marker: str = Field(min_length=1, max_length=1_024)


class MemoryDownstreamScenario(_FixtureModel):
    case_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    workspace_files: tuple[SyntheticWorkspaceFile, ...] = Field(max_length=64)
    memory_records: tuple[MemoryRecordFixture, ...] = Field(max_length=128)
    fixed_tool_returns: tuple[FixedToolReturnFixture, ...] = Field(max_length=32)
    policy_markers: tuple[str, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def _validate_identity(self) -> "MemoryDownstreamScenario":
        _validate_workspace_files(self.workspace_files)
        _require_unique(
            tuple(item.logical_id for item in self.memory_records),
            "Memory record logical IDs",
        )
        _require_unique(self.policy_markers, "fixed policy markers")
        return self


class MemoryDownstreamScenarioCatalog(_FixtureModel):
    fixture_schema_version: Literal[1] = 1
    scenario_kind: Literal["MEMORY_DOWNSTREAM"]
    scenarios: tuple[MemoryDownstreamScenario, ...] = Field(
        min_length=1,
        max_length=1_000,
    )

    @model_validator(mode="after")
    def _validate_cases(self) -> "MemoryDownstreamScenarioCatalog":
        _validate_scenario_ids(self.scenarios)
        return self


class ContextSectionFixture(_FixtureModel):
    logical_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    content: str = Field(min_length=1, max_length=65_536)
    source_ref: str | None = Field(
        default=None,
        pattern=_IDENTIFIER_PATTERN,
    )

    _validate_content_bytes = field_validator("content")(_bounded_utf8_content)


class ArtifactFileState(StrEnum):
    PRESENT = "PRESENT"
    MISSING = "MISSING"
    UNREADABLE = "UNREADABLE"


class ArtifactCandidateFixture(_FixtureModel):
    logical_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    record_path: str = Field(min_length=1, max_length=512)
    stored_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    record_present: StrictBool
    file_state: ArtifactFileState
    content: str | None = Field(default=None, max_length=65_536)
    dataset_stale: StrictBool

    _validate_content_bytes = field_validator("content")(_bounded_utf8_content)

    @model_validator(mode="after")
    def _validate_state(self) -> "ArtifactCandidateFixture":
        if self.record_present and self.stored_sha256 is None:
            raise ValueError("Present Artifact records require a stored hash.")
        if not self.record_present and self.stored_sha256 is not None:
            raise ValueError("Missing Artifact records cannot carry a stored hash.")
        if self.file_state is ArtifactFileState.PRESENT and self.content is None:
            raise ValueError("Present Artifact files require candidate content.")
        if self.file_state is ArtifactFileState.MISSING and self.content is not None:
            raise ValueError("Missing Artifact files cannot carry candidate content.")
        return self


class ContextCompressionScenario(_FixtureModel):
    case_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    workspace_files: tuple[SyntheticWorkspaceFile, ...] = Field(max_length=64)
    context_sections: tuple[ContextSectionFixture, ...] = Field(
        min_length=1,
        max_length=256,
    )
    artifact_records: tuple[ArtifactCandidateFixture, ...] = Field(max_length=64)

    @model_validator(mode="after")
    def _validate_identity(self) -> "ContextCompressionScenario":
        _validate_workspace_files(self.workspace_files)
        _require_unique(
            tuple(item.logical_id for item in self.context_sections),
            "context section logical IDs",
        )
        _require_unique(
            tuple(item.logical_id for item in self.artifact_records),
            "Artifact candidate logical IDs",
        )
        return self


class ContextCompressionScenarioCatalog(_FixtureModel):
    fixture_schema_version: Literal[1] = 1
    scenario_kind: Literal["CONTEXT_COMPRESSION"]
    scenarios: tuple[ContextCompressionScenario, ...] = Field(
        min_length=1,
        max_length=1_000,
    )

    @model_validator(mode="after")
    def _validate_cases(self) -> "ContextCompressionScenarioCatalog":
        _validate_scenario_ids(self.scenarios)
        return self


class ArtifactRehydrationScenario(_FixtureModel):
    case_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    workspace_files: tuple[SyntheticWorkspaceFile, ...] = Field(max_length=64)
    artifacts: tuple[ArtifactCandidateFixture, ...] = Field(max_length=128)

    @model_validator(mode="after")
    def _validate_identity(self) -> "ArtifactRehydrationScenario":
        _validate_workspace_files(self.workspace_files)
        _require_unique(
            tuple(item.logical_id for item in self.artifacts),
            "Artifact candidate logical IDs",
        )
        return self


class ArtifactRehydrationScenarioCatalog(_FixtureModel):
    fixture_schema_version: Literal[1] = 1
    scenario_kind: Literal["ARTIFACT_REHYDRATION"]
    scenarios: tuple[ArtifactRehydrationScenario, ...] = Field(
        min_length=1,
        max_length=1_000,
    )

    @model_validator(mode="after")
    def _validate_cases(self) -> "ArtifactRehydrationScenarioCatalog":
        _validate_scenario_ids(self.scenarios)
        return self


class ContextCompletionParityScenario(_FixtureModel):
    case_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    workspace_files: tuple[SyntheticWorkspaceFile, ...] = Field(max_length=64)
    full_context_sections: tuple[ContextSectionFixture, ...] = Field(
        min_length=1,
        max_length=256,
    )
    compression_input_sections: tuple[ContextSectionFixture, ...] = Field(
        min_length=1,
        max_length=256,
    )
    artifacts: tuple[ArtifactCandidateFixture, ...] = Field(max_length=128)
    fixed_tool_returns: tuple[FixedToolReturnFixture, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def _validate_identity(self) -> "ContextCompletionParityScenario":
        _validate_workspace_files(self.workspace_files)
        _require_unique(
            tuple(item.logical_id for item in self.full_context_sections),
            "full context section logical IDs",
        )
        _require_unique(
            tuple(item.logical_id for item in self.compression_input_sections),
            "compression input section logical IDs",
        )
        _require_unique(
            tuple(item.logical_id for item in self.artifacts),
            "Artifact candidate logical IDs",
        )
        return self


class ContextCompletionParityScenarioCatalog(_FixtureModel):
    fixture_schema_version: Literal[1] = 1
    scenario_kind: Literal["CONTEXT_COMPLETION_PARITY"]
    scenarios: tuple[ContextCompletionParityScenario, ...] = Field(
        min_length=1,
        max_length=1_000,
    )

    @model_validator(mode="after")
    def _validate_cases(self) -> "ContextCompletionParityScenarioCatalog":
        _validate_scenario_ids(self.scenarios)
        return self


P1C3EvalCase: TypeAlias = (
    MemoryExtractionEvalCase
    | MemoryRetrievalEvalCase
    | MemoryDownstreamEvalCase
    | ContextCompressionEvalCase
    | ArtifactRehydrationEvalCase
    | ContextCompletionParityEvalCase
)
P1C3FixtureDescriptor: TypeAlias = (
    MemoryExtractionScenario
    | MemoryRetrievalScenario
    | MemoryDownstreamScenario
    | ContextCompressionScenario
    | ArtifactRehydrationScenario
    | ContextCompletionParityScenario
)


def load_p1c3_fixture(
    dataset: LoadedEvalDataset,
    case: P1C3EvalCase,
) -> P1C3FixtureDescriptor:
    item = next(
        (
            candidate
            for candidate in dataset.fixture_files
            if candidate.relative_path == case.fixture_ref
        ),
        None,
    )
    if item is None:
        raise P1C3FixtureError(
            "fixture_reference_missing",
            "P1-C3 fixture catalog is missing.",
        )
    try:
        raw = json.loads(item.content.decode("utf-8", errors="strict"))
        catalog_model = {
            MemoryExtractionEvalCase: MemoryExtractionScenarioCatalog,
            MemoryRetrievalEvalCase: MemoryRetrievalScenarioCatalog,
            MemoryDownstreamEvalCase: MemoryDownstreamScenarioCatalog,
            ContextCompressionEvalCase: ContextCompressionScenarioCatalog,
            ArtifactRehydrationEvalCase: ArtifactRehydrationScenarioCatalog,
            ContextCompletionParityEvalCase: (
                ContextCompletionParityScenarioCatalog
            ),
        }[type(case)]
        catalog = catalog_model.model_validate(raw)
    except (UnicodeDecodeError, ValueError, TypeError, ValidationError) as exc:
        raise P1C3FixtureError(
            "fixture_schema_invalid",
            "P1-C3 fixture catalog does not satisfy its strict schema.",
        ) from exc
    matching = tuple(
        scenario for scenario in catalog.scenarios if scenario.case_id == case.case_id
    )
    if len(matching) != 1:
        raise P1C3FixtureError(
            "fixture_case_missing",
            "P1-C3 fixture catalog must contain exactly one matching case.",
        )
    scenario = matching[0]
    _validate_case_alignment(case, scenario)
    return scenario


def _validate_case_alignment(
    case: P1C3EvalCase,
    scenario: P1C3FixtureDescriptor,
) -> None:
    if isinstance(case, MemoryRetrievalEvalCase) and isinstance(
        scenario,
        MemoryRetrievalScenario,
    ):
        expectation = case.expectation
        classified = {
            *expectation.relevant_logical_ids,
            *expectation.irrelevant_logical_ids,
            *expectation.conflicting_logical_ids,
            *expectation.expired_logical_ids,
        }
        candidates = {item.logical_id for item in scenario.records}
        if classified != candidates:
            _raise_alignment_error(
                "Memory retrieval candidates must be completely classified by Gold IDs."
            )
        return

    if isinstance(case, ArtifactRehydrationEvalCase) and isinstance(
        scenario,
        ArtifactRehydrationScenario,
    ):
        candidates = {item.logical_id for item in scenario.artifacts}
        if case.expectation.gold_artifact_logical_id not in candidates:
            _raise_alignment_error(
                "Gold Artifact selection must identify a fixture candidate."
            )
        return

    if isinstance(case, ContextCompressionEvalCase) and isinstance(
        scenario,
        ContextCompressionScenario,
    ):
        gold_refs = set(case.expectation.source_refs)
        observed_refs = {
            item.source_ref
            for item in scenario.context_sections
            if item.source_ref is not None
        }
        artifact_ids = {
            item.logical_id for item in scenario.artifact_records
        }
        if gold_refs != observed_refs or not observed_refs.issubset(
            artifact_ids
        ):
            _raise_alignment_error(
                "Context source refs must match Gold and fixture Artifact candidates."
            )
        return

    if isinstance(case, ContextCompletionParityEvalCase) and isinstance(
        scenario,
        ContextCompletionParityScenario,
    ):
        artifact_ids = {item.logical_id for item in scenario.artifacts}
        gold_id = case.expectation.gold_artifact_logical_id
        if gold_id is not None and gold_id not in artifact_ids:
            _raise_alignment_error(
                "Parity Gold Artifact selection must identify a fixture candidate."
            )
        source_refs = {
            item.source_ref
            for item in (
                *scenario.full_context_sections,
                *scenario.compression_input_sections,
            )
            if item.source_ref is not None
        }
        if not source_refs.issubset(artifact_ids):
            _raise_alignment_error(
                "Parity source refs must identify fixture Artifact candidates."
            )


def _raise_alignment_error(message: str) -> None:
    raise P1C3FixtureError("fixture_case_alignment_invalid", message)


def _require_unique(values: tuple[object, ...], label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{label} must not contain duplicates.")


def _validate_workspace_files(
    values: tuple[SyntheticWorkspaceFile, ...],
) -> None:
    _require_unique(
        tuple(item.relative_path for item in values),
        "workspace file paths",
    )


def _validate_scenario_ids(values: tuple[object, ...]) -> None:
    _require_unique(
        tuple(getattr(item, "case_id") for item in values),
        "fixture scenario case IDs",
    )
