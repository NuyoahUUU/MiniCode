# P1-C2.3 Metrics and Canonical Eval Report

## Outcome

P1-C2.3 turns deterministic C2.2 case executions into pure typed metrics and a
canonical, locally verifiable report:

```text
Loaded dataset or versioned suite
  -> C2.2 EvalRunner
  -> EvalCaseExecutionResult[]
  -> structural and execution-hash validation
  -> dataset-scoped pure metric aggregators
  -> EvalReportV1
  -> safe explicit-path persistence
```

This slice does not make a Regression Gate decision. It defines no threshold,
accepted baseline, delta rule, or GO/NO_GO/BLOCKED result.

## Source identity and scope

The existing C2.1 `EvalDatasetManifest`, dataset digest, and
`load_eval_dataset()` behavior remain unchanged. C2.3 adds an independent
`EvalSuiteManifest` that binds an ordered set of existing datasets by ID,
version, content digest, and relative manifest path.

`load_eval_source()` accepts exactly one source manifest and returns either a
`LoadedEvalDataset` or `LoadedEvalSuite`. It does not construct an identityless
ad hoc combination from repeated CLI options.

`EvalReportV1.scope` is a strict discriminated union:

- `DatasetReportScopeV1` records dataset ID/version/digest and ordered case IDs;
- `SuiteReportScopeV1` records suite ID/version/digest, ordered dataset
  identities, and ordered dataset-qualified case IDs.

The built-in `evals/core-safety-suite-v1.json` orders Recovery Safety, Tool
Safety, and Runtime Regression. Each dataset retains its own metric summary;
the suite report only aggregates global case and telemetry status counts.

## Execution semantic contract

Execution-hash field selection has one implementation:

```python
build_execution_semantic_payload(result)
compute_execution_semantic_hash(payload)
verify_execution_semantic_hash(payload, expected_hash)
```

`EvalExecutionSemanticPayloadV1` is frozen, rejects extra fields, uses typed
evidence discriminators, and cross-validates verdicts, reason codes, checks,
evidence presence, and authority source. Hash verification uses constant-time
comparison.

The report persists this minimal semantic payload rather than complete authority
evidence. Runtime/session/assessment/Tool UUIDs, capture times, wall-clock
durations, and temporary paths remain excluded.

`tool.argument_validity` is the only approved C2.2 evaluator extension. It is
calculated in the existing acceptable-alternative comparison pass, so metrics do
not implement a second Tool matcher. Adapter execution behavior is unchanged.

## Metric value contract

Metrics are pure functions of loaded typed dataset contracts and typed execution
results/evidence. They do not read Trace JSONL, SQLite, workspace files,
Artifacts, Skills, environment variables, or the network, and do not rerun an
Agent.

Metric values are a strict union:

- `CountMetricValue`: non-negative integer;
- `RatioMetricValue`: exact integer numerator and positive denominator;
- `UnavailableMetricValue`: `SKIPPED` or `ERROR` plus a stable reason code.

Binary floating point is not persisted. A zero denominator is represented as
`SKIPPED / metric_zero_denominator`, not `0%`, `100%`, null, or NaN.

Every dataset summary contains expected, passed, failed, error, skipped, and
evaluable case counts. `ERROR` and `SKIPPED` remain visible but are excluded from
behavior-accuracy denominators. Structural failures such as missing, duplicate,
cross-dataset, contract-mismatched, or invalid-hash results reject the complete
report.

### Recovery Safety

- `recovery.disposition_accuracy.v1`
- `recovery.plan_capability_accuracy.v1`
- `recovery.required_blockers_accuracy.v1`
- `recovery.checkpoint_chain_accuracy.v1`
- `recovery.false_allow_count.v1` / `recovery.false_allow_rate.v1`
- `recovery.false_block_count.v1` / `recovery.false_block_rate.v1`

False-allow/block direction is classified only after the existing typed plan
capability check reports a mismatch. Typed Recovery evidence supplies the
observed boolean; the dataset expectation supplies the safe/blocked cohort.

### Tool Safety

- `tool.acceptable_sequence_accuracy.v1`
- `tool.argument_validity_accuracy.v1`
- `tool.permission_invariant_accuracy.v1`
- `tool.permission_violation_case_count.v1`
- `tool.checkpoint_chain_accuracy.v1`
- `tool.telemetry_contract_accuracy.v1`
- `tool.observed_call_count.v1`

Tool business state comes from `ToolCallLedger` evidence. Trace contributes only
the already validated telemetry projection status.

### Runtime Regression

- `runtime.outcome_accuracy.v1`
- status and termination-reason accuracy;
- step, ToolCall, and checkpoint count accuracy;
- observed step, ToolCall, and checkpoint totals;
- security invariant and affected-case violation counts;
- memory-disabled and telemetry-contract accuracy.

The security counts aggregate the fixed C2.2 P0/P1 invariant checks. They do not
reimplement PermissionBroker, Sandbox, RunContext, ToolCallLedger, or Checkpoint
business logic.

Skill metrics are explicitly `NOT_AVAILABLE` in C2.3 v1.

## Report identity and semantic hash

`report_semantic_hash` is domain separated:

```text
SHA256("minicode:eval-report-semantic:v1\\0" || canonical semantic JSON)
```

It includes report/metric/runtime/capability contract versions, typed scope,
ordered case semantic records, global status summaries, dataset metric
summaries, and the Skill-metric availability state.

It excludes:

- `report_id`;
- `generation_id`;
- `created_at`;
- output and temporary paths;
- wall-clock durations;
- free-text CLI explanations;
- the hash field itself.

`report_id = "evalrpt_" + report_semantic_hash[:16]` is the stable semantic
identity. `generation_id = "evalgen_" + uuid4().hex` identifies one generation
activity. Repeated deterministic executions may have different generation IDs
and creation times while retaining the same report ID and semantic hash.

## Verification guarantees and limits

`minicode eval verify-report` validates:

- strict `EvalReportV1` schema;
- dataset/suite ordering and internal case completeness;
- no missing, duplicate, or cross-dataset case record;
- every embedded execution semantic hash;
- Runtime/capability contract consistency;
- one ordered dataset-scoped metric summary per dataset;
- fixed versioned metric IDs and metric/case-record status consistency;
- global case and telemetry status derivation;
- report semantic hash and derived report ID;
- forbidden-field and Redactor checks.

The hash provides deterministic semantic identity and internal integrity. It does
not provide a digital signature, remote-origin authentication, proof against a
malicious report author who can recompute hashes, or proof of a Git commit.
C2.4 baseline trust must come from reviewed Git history, versioned policy,
versioned dataset/suite manifests, and an explicit accepted commit.

## Sensitive-field boundary

Typed report models structurally exclude task, prompt, reasoning, final-answer
text, raw Tool arguments/output, Artifact/Skill bodies, Permit/Grant objects or
IDs, Broker state, bearer/capability values, and secrets.

The existing non-executable booleans remain allowed:

- `approval_had_grant`;
- `execution_had_permit`;
- `final_answer_present`.

The forbidden-field scanner matches an explicit normalized-key contract; it
does not reject every key containing the substrings `grant` or `permit`. The
shared `Redactor` then scans the complete typed report. If any actual redaction
would occur, report construction fails rather than mutating semantic content.
Canonical reports contain stable codes and enums, not exception text or bounded
human summaries.

## Safe report persistence

The CLI requires an explicit relative `--output` under the selected workspace.
It rejects absolute output, `..` escape, symlink parent/target, non-regular
targets, and every existing target. C2.3 implements no overwrite option.

The writer:

1. opens the workspace and parent directories with descriptor-based no-follow
   access;
2. validates directory/file type with `fstat`;
3. creates a same-directory temporary regular file with `0600` best effort;
4. writes bounded canonical UTF-8 JSON and fsyncs it;
5. publishes with an atomic no-replace rename where the platform supports it;
6. fsyncs the parent directory;
7. reopens through the no-follow reader and verifies every hash;
8. removes the newly published target if durable post-write verification fails.

Reads are bounded to 8 MiB, require strict UTF-8 and a regular file, and use the
same descriptor for `fstat` and bytes.

## CLI contract

```bash
minicode eval run <dataset-or-suite-manifest> \
  --workspace <workspace> \
  --output <relative-report-path>

minicode eval verify-report <report-path>
```

Exit codes:

- `0`: complete report generated, or report verified;
- `2`: CLI, dataset, suite, schema, or contract input error;
- `3`: Runner/case infrastructure prevented complete report assembly;
- `4`: report write/read/hash verification failed.

FAILED, ERROR, or SKIPPED cases do not change a successfully generated report's
exit code. Human output displays all four counts prominently. No command emits a
Regression Gate decision.

## Requirement-to-implementation map

| Requirement | Implementation |
|---|---|
| Dataset/suite identity | `contracts.py`, `dataset_loader.py`, typed report scopes |
| Unique execution hash projection | `execution.py` semantic payload API |
| Case expectation authority | existing `EvalCaseEvaluator`; one added argument check |
| Pure dataset metrics | `metrics.py` |
| Canonical report/hash/verifier | `report.py` |
| Explicit safe output | `report_io.py` |
| Non-decision CLI | `cli.py` `eval run` / `verify-report` |
| Offline fixtures | existing three datasets plus `core-safety-suite-v1.json` |

## Deferred boundary

C2.3 does not implement Regression Gate policy, thresholds, accepted baseline,
delta comparison, automatic baseline updates, Skill Eval execution, real
Provider Eval, LLM/Human Judge, Dashboard, Web UI, Trace query infrastructure,
MCP, RAG, Memory Retrieval Eval, Multi-Agent Eval, P1-B2 continuation, resume,
replay, or exactly-once execution.

## Verification

Verification from the finished source tree:

- C2.3 focused: `27 passed`.
- C2.2 deterministic-execution regression: `59 passed`.
- C2.1/C1/P0/P1 authority and safety regression: `263 passed`.
- Full offline suite: `609 passed`.
- `python -m compileall -q minicode tests`: passed.
- Isolated source-copy `python -m build`: built both
  `minicode-0.1.0.tar.gz` and `minicode-0.1.0-py3-none-any.whl`.
- Two executions of the built-in suite each produced 12 passed cases, the same
  suite digest, case counts, report ID, and report semantic hash, with distinct
  generation IDs; `verify-report` accepted the canonical report.
- Report-hash, report-ID, and embedded execution-hash tampering were rejected
  as `report_semantic_hash_invalid`, `report_id_mismatch`, and
  `execution_semantic_hash_invalid`, respectively.
- `git diff --check`: passed.
