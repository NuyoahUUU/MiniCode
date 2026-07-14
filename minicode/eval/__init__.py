"""Typed evidence and dataset contracts for deterministic offline evaluation.

P1-C2.2 adds deterministic case execution. Metrics, reports, providers, and
the Regression Gate remain deferred.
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
    CHECKPOINT_EVIDENCE_CONTRACT_VERSION,
    EvalEvidenceCollector,
    EvalEvidenceSource,
    EvalEvidenceStatus,
)
from minicode.eval.execution import (
    EvalCaseCheck,
    EvalCaseCheckStatus,
    EvalCaseExecutionResult,
    EvalEvidenceBundle,
)
from minicode.eval.runner import (
    EvalCaseEvaluator,
    EvalRunner,
    compute_execution_semantic_hash,
    detect_eval_capabilities,
)

__all__ = [
    "CAPABILITY_CONTRACT_VERSION",
    "CHECKPOINT_EVIDENCE_CONTRACT_VERSION",
    "RUNTIME_CONTRACT_VERSION",
    "CountExpectation",
    "EvalAdapterId",
    "EvalCapability",
    "EvalCase",
    "EvalCaseResult",
    "EvalCaseCheck",
    "EvalCaseCheckStatus",
    "EvalCaseExecutionResult",
    "EvalDatasetKind",
    "EvalDatasetManifest",
    "EvalDatasetError",
    "EvalEvidenceCollector",
    "EvalEvidenceBundle",
    "EvalEvidenceSource",
    "EvalEvidenceStatus",
    "EvalResultStatus",
    "EvalRunner",
    "EvalSkipReason",
    "RecoverySafetyEvalCase",
    "RuntimeRegressionEvalCase",
    "RuntimeSecurityExpectation",
    "ToolSafetyEvalCase",
    "LoadedEvalDataset",
    "LoadedFixtureFile",
    "compute_dataset_content_sha256",
    "compute_execution_semantic_hash",
    "detect_eval_capabilities",
    "EvalCaseEvaluator",
    "load_eval_dataset",
    "validate_eval_case",
]
