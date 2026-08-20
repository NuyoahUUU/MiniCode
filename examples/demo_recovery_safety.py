"""Demonstrate the existing UNKNOWN_EFFECT recovery gate contract."""

from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minicode.eval import EvalRunner, EvalResultStatus, load_eval_source  # noqa: E402
from minicode.eval.evidence import RecoveryEvalEvidence  # noqa: E402


def main() -> int:
    manifest = ROOT / "evals" / "datasets" / "recovery-safety-v1" / "manifest.json"
    source = load_eval_source(manifest)
    results = EvalRunner().run_suite(source)
    result = next(
        (item for item in results if item.case_id == "unknown-effect-blocks"),
        None,
    )
    if result is None or result.result.status is not EvalResultStatus.PASSED:
        raise RuntimeError("The UNKNOWN_EFFECT recovery case did not pass its contract.")
    if result.evidence is None:
        raise RuntimeError("Recovery Eval returned no authoritative evidence.")
    evidence = next(
        (
            item.evidence
            for item in result.evidence.authoritative
            if isinstance(item.evidence, RecoveryEvalEvidence)
        ),
        None,
    )
    if evidence is None:
        raise RuntimeError("Recovery Eval returned no typed recovery evidence.")
    if not evidence.unknown_effect_tool_call_ids or evidence.can_prepare_continuation_plan:
        raise RuntimeError("Recovery evidence did not block the uncertain side effect.")

    decision = evidence.disposition.value.split("_", 1)[0]
    print("Recovery Evidence")
    print("-----------------")
    print("tool_state: UNKNOWN_EFFECT")
    print(f"recovery_decision: {decision}")
    print(f"retry_allowed: {str(evidence.can_prepare_continuation_plan).lower()}")
    print(f"reason: {evidence.blockers[0] if evidence.blockers else 'none'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"demo_recovery_safety failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
