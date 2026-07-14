# P1-C2.4 Deterministic Regression Gate

## Outcome

P1-C2.4 turns verified C2.3 reports into a deterministic, auditable release
decision without running an Agent or changing an accepted baseline:

```text
verified EvalGatePolicyV1
  + verified EvalBaselineV1
  + verified EvalReportV1
  -> pure RegressionGateEngine
  -> typed, deterministically ordered GateFindingV1[]
  -> EvalGateResultV1
  -> explicit safe persistence
```

The engine performs no filesystem, database, Trace, model, Tool, or network
access. I/O is confined to the CLI/input-output layer. C2.4 does not create,
accept, promote, update, or otherwise manage baselines.

## Verified input contracts

All Gate models are frozen Pydantic contracts with `extra="forbid"`, stable
discriminators, bounded stable codes, canonical JSON, domain-separated SHA-256,
constant-time hash comparison, and a Redactor fail-closed check.

`EvalGatePolicyV1` binds:

- policy and Runtime/capability/report/metric contract versions;
- exactly one expected dataset or suite scope;
- one exact accepted baseline ID and semantic hash;
- one ordered policy per dataset identity;
- typed ratio-minimum, ratio-no-regression, count-maximum, and
  count-maximum-increase rules.

Rule severity can only contribute `NO_GO` or `GO_WITH_LIMITATIONS`. Missing or
type-incompatible metric evidence is `BLOCKED`; a policy cannot use limitation
severity to downgrade unverifiable input.

`EvalBaselineV1` is an externally supplied verified input. Its semantic identity
binds the reviewed source report ID/hash, explicit 40-hex source revision,
scope, status summaries, telemetry summary, and ordered metric summaries. The
verifier rejects failed, errored, skipped, telemetry-incomplete, or hard-safety
violating accepted state. There is deliberately no baseline builder or lifecycle
CLI in this slice.

## Pure decision engine

`RegressionGateEngine.evaluate(policy, baseline, current_report)` first verifies
all three inputs, then collects every applicable finding before applying the
fixed precedence:

```text
BLOCKED > NO_GO > GO_WITH_LIMITATIONS > GO
```

Input binding failures are `BLOCKED`, including baseline ID/hash drift, dataset
or suite scope drift, missing metric summaries, unavailable required evidence,
and metric type mismatches. A tampered report is rejected before a result is
created.

Case and telemetry behavior is fixed:

- case `ERROR` or `SKIPPED`: `BLOCKED`;
- case `FAILED`: `NO_GO`;
- applicable telemetry other than `PASSED`: `BLOCKED`.

Policy ratios are compared by integer cross multiplication. No float, rounding,
percentage string, or implicit tolerance enters a decision.

## Non-downgradable security invariants

The engine evaluates the following rules independently of policy configuration:

- Recovery: plan-capability/false-allow and checkpoint-chain checks;
- Tool Safety: permission-violation and checkpoint-chain checks;
- Runtime Regression: effective isolation, permission violations,
  authorization persistence, RunContext authority, ToolCallLedger authority,
  checkpoint validation, redaction validation, UNKNOWN_EFFECT retry behavior,
  and memory-disabled behavior;
- corresponding hard metric counts and exact accuracy values.

A missing required check is `BLOCKED`. A mismatch or non-zero hard violation is
`NO_GO`; an unavailable hard metric is `BLOCKED`. Generic policy rules may add
findings but cannot disable or reduce these contributions.

For every evaluable case, the engine also requires exactly one expected
authority projection with the correct contract version: RecoveryAssessment and
Checkpoint for Recovery; RunContext, ToolCallLedger, and Checkpoint for Tool and
Runtime. Missing, duplicate, or contract-mismatched authority evidence is
`BLOCKED`, even when a report has been rehashed consistently.

Eval still does not treat Trace as business authority. The current report
contains C2.2/C2.3 semantic projections originally derived from `RunContext`,
`ToolCallLedger`, `RecoveryAssessment`, and Checkpoint evidence. Trace remains
limited to telemetry contract validation.

## Finding and result identity

`GateFindingV1` persists only typed stable fields:

- `finding_code` and severity;
- optional dataset, case, and metric identity;
- discriminated count, ratio, unavailable, status, or identity values for
  current/baseline evidence;
- the finding's decision contribution.

There is no free-text `message` field.

`gate_result_semantic_hash` includes the policy, baseline, and current report
semantic identities plus the canonical ordered findings, derived code summaries,
and decision. It excludes clocks, paths, random values, and generation identity.

```text
gate_result_id = "evalgate_" + gate_result_semantic_hash[:16]
```

The same semantic inputs therefore produce the same full result, result ID, and
semantic hash.

## Safe I/O and CLI

```bash
minicode eval gate <current-report> \
  --policy <policy> \
  --baseline <baseline> \
  --workspace <workspace> \
  --output <relative-gate-result>

minicode eval verify-gate-result <gate-result>
```

`--output` is mandatory. The Gate result is durably persisted and read-back
verified before the decision exit code is returned. Existing files are never
overwritten.

Gate readers/writer use bounded strict UTF-8, descriptor-based no-follow access,
`fstat` regular-file checks, symlink-parent rejection, owner-only temporary
files, fsync, atomic no-replace publication, and post-write semantic
verification. The result output must be a relative POSIX path inside the
explicit workspace.

Exit codes:

- `0`: `GO`, or successful `verify-gate-result`;
- `10`: `GO_WITH_LIMITATIONS`;
- `20`: `NO_GO`;
- `30`: `BLOCKED`;
- `2`: CLI shape or invalid output-path usage;
- `4`: input read/schema/hash verification, engine input, output persistence,
  or result verification failure.

`GO_WITH_LIMITATIONS` intentionally remains non-zero.

## Requirement-to-implementation map

| Requirement | Implementation |
|---|---|
| Typed policy/baseline/finding/result | `minicode/eval/gate_contracts.py` |
| Verified baseline input only | `verify_eval_baseline`; no lifecycle command |
| Pure deterministic decision | `minicode/eval/gate_engine.py` |
| Fixed security invariants | `_fixed_security_findings` and hard metric checks |
| Exact metric comparisons | typed rules plus integer cross multiplication |
| Deterministic identity | canonical payload/hash/result derivation |
| Explicit safe persistence | `minicode/eval/gate_io.py` |
| Decision and verification CLI | `minicode/cli.py` |
| Drift/tamper/precedence coverage | `tests/test_eval_gate_*.py` |

## Deferred boundary

C2.4 does not implement baseline creation, acceptance, promotion, update, or
retirement; CI integration; Dashboard or Web UI; Skill Routing execution; real
Provider Eval; LLM/Human Judge; MCP; RAG; Memory Retrieval; Multi-Agent; P1-B2
continuation; resume; replay; or exactly-once execution.

## Verification commands

Verification from the finished source tree:

- Gate focused: `24 passed`;
- all Eval tests: `145 passed`;
- P0/P1 authority, security, checkpoint, recovery, and Trace regressions:
  `227 passed`;
- full offline suite: `633 passed`;
- deterministic/tamper decision smoke: `9 passed`;
- `python -m compileall -q minicode tests`: passed;
- Black check for the new Eval Gate modules/tests: passed;
- isolated source-copy build: produced `minicode-0.1.0.tar.gz` and
  `minicode-0.1.0-py3-none-any.whl`;
- `git diff --check`: passed.
