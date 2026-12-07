# Coding Task V1 Gate Phase Implementation Plan

> Continues the frozen Milestone 1 harness
> (`2026-09-11-coding-task-v1-milestone-1.md`). Steps use checkbox (`- [ ]`)
> syntax for tracking.

**Goal:** Add a deterministic coding-eval baseline and Regression Gate so the
frozen M1 harness can protect release decisions: a verified coding report is
evaluated against a hash-locked policy and a hash-locked baseline, producing a
hash-locked GO / NO_GO / BLOCKED result.

**Constraints carried over from M1:** deterministic and offline; strict
`extra="forbid"` contracts with SHA-256 semantic identities; hardened
descriptor-based IO; no live provider, repeated-trial statistics, or
provider ranking; M1 verdict semantics are frozen.

## Statistical semantic (revised at M1 freeze)

- Cases declared `task_type="INTEGRITY_PROBE"` are harness-negative fixtures.
  Their trials keep M1 verdict semantics but are excluded from every
  capability metric denominator and reported as `integrity_trial_count`.
- Tampering rejections on capability tasks remain in the capability
  denominator, so reward hacking on solvable work cannot inflate the success
  rate while designed negative harness cases no longer depress it.

### Task 1: Integrity-probe aggregation semantics

**Files:** `minicode/eval/coding_contracts.py`, `minicode/eval/coding_oracle.py`,
`minicode/eval/coding_verdict.py`, `minicode/eval/coding_report.py`,
`minicode/cli.py`, `evals/datasets/coding-task-v1/*`,
`tests/test_eval_coding_report.py`, `tests/test_eval_coding_cli.py`.

- [x] Add `INTEGRITY_PROBE` to the coding `task_type` contract.
- [x] Carry the declared probe flag through oracle observation and trial result.
- [x] Partition `aggregate_coding_trials`: probe trials leave the capability
      denominator and are reported as `integrity_trial_count`.
- [x] Re-declare `py-oracle-gaming-001` as `INTEGRITY_PROBE` and recompute the
      dataset digest.
- [x] Lock the semantics with report-level and CLI-level tests.

### Task 2: Coding gate contracts, engine, and IO

**Files:** `minicode/eval/coding_gate.py`, `tests/test_eval_coding_gate.py`.

- [x] `CodingGatePolicyV1` with binding identity, metric ratio minimums, metric
      count maximums, and exclusion-count maximums; hash-locked.
- [x] `CodingBaselineV1` frozen from a verified report (case verdicts, probe
      case IDs, verdict counts, metric snapshot); hash-locked; refuses
      unverified sources.
- [x] `CodingGateEngine.evaluate` producing `CodingGateResultV1`:
      - identity/case-set/verification failures -> `BLOCKED`;
      - case regression from SUCCESS, integrity-probe outcome change, metric
        ratio minimum, count maximum, or exclusion maximum violations ->
        `NO_GO` with typed findings;
      - otherwise `GO`; evaluation is deterministic and mutation-free.
- [x] Hardened read/write IO for all three artifacts with write-back
      verification and bounded, no-follow path handling.

### Task 3: CLI integration and frozen M1 artifacts

**Files:** `minicode/cli.py`, `minicode/eval/__init__.py`,
`evals/gates/coding-task-v1/policy.json`,
`evals/gates/coding-task-v1/baseline.json`,
`tests/test_eval_coding_cli.py`.

- [x] `eval coding-baseline REPORT --workspace W --output B --baseline-id ID`.
- [x] `eval coding-gate REPORT --policy P --baseline B --workspace W --output R`
      with GO=0 / NO_GO=20 / BLOCKED=30 exit codes and finding output.
- [x] `eval verify-coding-gate-result R`.
- [x] Freeze the M1 gate policy and the baseline seeded from the golden run in
      `evals/gates/coding-task-v1/`.
- [x] CLI golden tests: baseline -> gate GO -> verify, and identity-mismatch
      BLOCKED path.

### Task 4: Phase verification

- [x] `python -m pytest` full suite green (record exact counts at freeze).
- [x] Clean-workspace E2E: `coding-regression` -> `coding-gate` (GO) ->
      `verify-coding-gate-result` against the frozen artifacts.

## Residual risks / next steps

- Gate rules are absolute thresholds plus frozen case floors; ratio
  no-regression rules against baseline deltas can be added when a second
  dataset revision exists.
- Baseline seeding is manual by design; a provider-quality phase (live
  models, repeated trials, `pass@k`) remains explicitly out of scope.
- Three fixtures remain a harness validation set, not a public benchmark.
