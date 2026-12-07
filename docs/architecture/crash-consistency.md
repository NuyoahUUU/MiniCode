# Crash Consistency and Tool Execution Fail-Closed Behavior

This document records the tool-execution crash-consistency contract, the
failure windows that were audited, and the behavior that is verified by tests.
It complements
[Runtime state and checkpoints](runtime-state-and-checkpoints.md), which
describes the boundary model itself.

## The contract

`TOOL_STARTED` is the durable record that a Tool call may have produced a side
effect. Two rules follow:

1. **A side-effecting Tool runs only if its `STARTED` boundary is durable.**
   `RunToolCallLifecycle.started` reports whether the checkpoint was persisted.
   `ToolExecutor` refuses to invoke a non-`READ_ONLY` tool when it was not, and
   records the terminal `FAILED` state with error code
   `started_checkpoint_not_durable`.
2. **Recovery never resumes past an unknown effect.** A durable `STARTED`
   without a terminal record is classified `UNKNOWN_EFFECT` with
   `retry_allowed=false`. Assessment and continuation planning stay blocked.

Rule 1 makes the dangerous window unreachable rather than merely detectable.
Before it, a swallowed `TOOL_STARTED` save could leave a side effect on disk
with no durable record that it happened, and recovery would classify the run as
a safe boundary.

## Audited failure windows

| Window | Crash point | Durable evidence | Classified as | Retry |
| --- | --- | --- | --- | --- |
| A | Before `PROPOSED` persists | none | no execution occurred | n/a |
| B | After `PROPOSED`, before `STARTED` persists | `PROPOSED` | refused before execution | not attempted |
| C | After `STARTED` persists, before the tool runs | `STARTED` | `UNKNOWN_EFFECT` | denied |
| D | Tool ran, before `TERMINAL` persists | `STARTED` | `UNKNOWN_EFFECT` | denied |
| E | Tool returned, terminal save lost | prior chain | `run_status_mismatch` / chain invalid | denied |

Window B is the one that was fail-open. Windows C and D are inherently
ambiguous and stay fail-closed by classification rather than by inference.
The runtime does not claim exactly-once semantics; it claims that no window
permits an unsafe automatic retry.

## Verification

`tests/test_runtime_crash_consistency.py` injects checkpoint-store failures at
named boundaries and asserts:

- a side-effecting Tool never runs when `TOOL_STARTED` is not durable, and the
  source file is unchanged;
- no side-effecting call is recorded as `STARTED` or `SUCCEEDED` in that case;
- `checkpoint_degraded` is visible on the run result;
- recovery never reports a continuation-safe boundary after a lost `STARTED`
  save;
- eval evidence built from a degraded run raises instead of producing a result;
- an ordinary run with a durable `STARTED` boundary is unaffected.

The eval-side separation is verified in
`tests/test_eval_coding_evidence_trust.py`: a trial whose runtime evidence
cannot be trusted is `INVALID` with reason `UNTRUSTWORTHY_EVIDENCE` and leaves
the capability denominator, while a harness failure remains `ERROR`.

## Report determinism

Coding report semantic identity excludes wall-clock measurements. `duration_ms`
values remain in the payload for readers, but they do not enter
`oracle_observation_hash` or the report semantic hash. Two repeated offline runs
of the same dataset therefore share one identity, as the
[professional coding agent Eval design](../superpowers/specs/2026-09-11-professional-coding-agent-eval-design.md)
requires in Section 17. `tests/test_eval_coding_determinism.py` locks this.

## Known limitations

- Persistence is best-effort. A failed checkpoint write is reported through
  `checkpoint_degraded` and Trace, not repaired.
- The runtime has no reconciliation path. `UNKNOWN_EFFECT` stays blocked; it is
  never resolved by re-running the original command.
- Isolation remains the truthful `HARDENED_PROCESS` level; this contract adds no
  filesystem or network confinement.
- `evals/gates/coding-task-v1/baseline.json` stores a
  `source_report_semantic_hash` seeded before determinism was fixed and is not
  reproducible from the current harness. The gate does not compare that field,
  so decisions are unaffected; regenerating a baseline requires an explicit
  promotion through `minicode eval coding-baseline`.
