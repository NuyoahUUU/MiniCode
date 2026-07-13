"""Typed evidence contracts for offline evaluation.

P1-C1 only exposes authoritative evidence. Dataset loading, metrics, providers,
and the Eval runner remain P1-C2 work.
"""

from minicode.eval.contracts import (
    RUNTIME_CONTRACT_VERSION,
    EvalCaseResult,
    EvalDatasetKind,
    EvalDatasetManifest,
    EvalResultStatus,
    EvalSkipReason,
)
from minicode.eval.evidence import (
    EvalEvidenceCollector,
    EvalEvidenceStatus,
)

__all__ = [
    "RUNTIME_CONTRACT_VERSION",
    "EvalCaseResult",
    "EvalDatasetKind",
    "EvalDatasetManifest",
    "EvalEvidenceCollector",
    "EvalEvidenceStatus",
    "EvalResultStatus",
    "EvalSkipReason",
]
