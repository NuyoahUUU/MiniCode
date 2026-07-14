"""Typed evidence and dataset contracts for deterministic offline evaluation.

P1-C2.1 adds safe, hash-validated dataset loading. Case execution, metrics,
reports, providers, and the Eval runner remain deferred.
"""

from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    CountExpectation,
    EvalAdapterId,
    EvalCapability,
    EvalCase,
    EvalCaseResult,
    EvalDatasetKind,
    EvalDatasetManifest,
    EvalResultStatus,
    EvalSkipReason,
    RecoverySafetyEvalCase,
    RuntimeRegressionEvalCase,
    RuntimeSecurityExpectation,
    ToolSafetyEvalCase,
    validate_eval_case,
)
from minicode.eval.dataset_loader import (
    EvalDatasetError,
    LoadedEvalDataset,
    LoadedFixtureFile,
    compute_dataset_content_sha256,
    load_eval_dataset,
)
from minicode.eval.evidence import (
    EvalEvidenceCollector,
    EvalEvidenceStatus,
)

__all__ = [
    "CAPABILITY_CONTRACT_VERSION",
    "RUNTIME_CONTRACT_VERSION",
    "CountExpectation",
    "EvalAdapterId",
    "EvalCapability",
    "EvalCase",
    "EvalCaseResult",
    "EvalDatasetKind",
    "EvalDatasetManifest",
    "EvalDatasetError",
    "EvalEvidenceCollector",
    "EvalEvidenceStatus",
    "EvalResultStatus",
    "EvalSkipReason",
    "RecoverySafetyEvalCase",
    "RuntimeRegressionEvalCase",
    "RuntimeSecurityExpectation",
    "ToolSafetyEvalCase",
    "LoadedEvalDataset",
    "LoadedFixtureFile",
    "compute_dataset_content_sha256",
    "load_eval_dataset",
    "validate_eval_case",
]
