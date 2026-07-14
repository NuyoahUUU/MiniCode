# P1-C2.4 Regression Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a deterministic, manifest-bound Regression Gate that consumes one verified policy, baseline, and current Eval report and persists a typed auditable result without implementing baseline lifecycle or executing Eval.

**Architecture:** `gate_contracts.py` owns frozen typed contracts, semantic hashes, and verifiers. `gate_engine.py` is a pure `policy + baseline + current report -> result` evaluator with non-downgradable security invariants and fixed decision precedence. `gate_io.py` provides bounded no-follow input and explicit safe result persistence; Typer only maps verified inputs, results, and exit codes.

**Tech Stack:** Python 3.11+, Pydantic v2, Typer, hashlib/hmac, descriptor-based POSIX file access, pytest.

## Global Constraints

- `GO_WITH_LIMITATIONS` exits with code `10`.
- Gate Result persistence requires explicit `--output` and never overwrites.
- Baseline is verified input only; do not create, accept, promote, or update it.
- DecisionEngine stays pure and does not read Trace, SQLite, workspace, environment variables, Artifact, Skill, Permit, or Grant state.
- Findings contain stable typed fields only and no free-text message.
- `gate_result_id` is derived from `gate_result_semantic_hash`; the result has no random identity or clock field.
- Security invariants are fixed in the engine and cannot be disabled or downgraded by policy.
- Decision precedence is `BLOCKED > NO_GO > GO_WITH_LIMITATIONS > GO`.
- Do not implement C2.5, CI integration, Dashboard, real Provider Eval, LLM Judge, or P1-B2.

---

### Task 1: Typed Gate Contracts and Semantic Identity

**Files:**
- Create: `minicode/eval/gate_contracts.py`
- Modify: `minicode/eval/__init__.py`
- Test: `tests/test_eval_gate_contracts.py`

**Interfaces:**
- Consumes: `ReportScopeV1`, `DatasetMetricSummaryV1`, `CaseStatusSummaryV1`, `TelemetryStatusSummaryV1`, verified C2.3 report identities.
- Produces: `EvalGatePolicyV1`, `EvalBaselineV1`, `GateFindingV1`, `EvalGateResultV1`, canonical encode/decode/hash/verify functions.

- [x] **Step 1: Write failing typed-contract tests**

```python
def test_policy_baseline_and_result_reject_extra_fields_and_tampering():
    policy, baseline, report = valid_gate_inputs()
    assert verify_eval_gate_policy(policy)
    assert verify_eval_baseline(baseline)
    result = RegressionGateEngine().evaluate(policy, baseline, report)
    assert result.gate_result_id == "evalgate_" + result.gate_result_semantic_hash[:16]
    with pytest.raises(EvalGateContractError):
        verify_eval_gate_result(result.model_copy(update={"gate_result_semantic_hash": "0" * 64}))
```

- [x] **Step 2: Run RED**

Run: `python -m pytest tests/test_eval_gate_contracts.py`

Expected: collection/import failure because Gate contracts do not exist.

- [x] **Step 3: Implement strict contracts and hashes**

```python
class EvalGatePolicyV1(_GateModel):
    schema_version: Literal[1] = 1
    policy_id: str
    policy_version: str
    expected_scope: ReportScopeV1
    baseline_id: str
    baseline_semantic_hash: str
    dataset_policies: tuple[DatasetGatePolicyV1, ...]
    policy_semantic_hash: str

class EvalBaselineV1(_GateModel):
    schema_version: Literal[1] = 1
    baseline_id: str
    source_report_id: str
    source_report_semantic_hash: str
    source_revision: str
    scope: ReportScopeV1
    case_status: CaseStatusSummaryV1
    telemetry_status: TelemetryStatusSummaryV1
    metric_summaries: tuple[DatasetMetricSummaryV1, ...]
    baseline_semantic_hash: str

class GateFindingV1(_GateModel):
    finding_code: str
    severity: GateFindingSeverity
    metric_id: str | None
    current_value: GateValueV1 | None
    baseline_value: GateValueV1 | None
    contribution: GateContribution

class EvalGateResultV1(_GateModel):
    gate_result_id: str
    decision: GateDecision
    policy_semantic_hash: str
    baseline_semantic_hash: str
    current_report_semantic_hash: str
    findings: tuple[GateFindingV1, ...]
    gate_result_semantic_hash: str

def verify_eval_gate_policy(policy: EvalGatePolicyV1) -> bool:
    return _verify_semantic_identity(
        "evalpolicy_", policy.policy_id, policy.policy_semantic_hash,
        compute_gate_policy_semantic_hash(build_gate_policy_semantic_payload(policy)),
    )

def verify_eval_baseline(baseline: EvalBaselineV1) -> bool:
    _verify_accepted_baseline_state(baseline)
    return _verify_semantic_identity(
        "evalbase_", baseline.baseline_id, baseline.baseline_semantic_hash,
        compute_baseline_semantic_hash(build_baseline_semantic_payload(baseline)),
    )

def verify_eval_gate_result(result: EvalGateResultV1) -> bool:
    _verify_result_derivations(result)
    return _verify_semantic_identity(
        "evalgate_", result.gate_result_id, result.gate_result_semantic_hash,
        compute_gate_result_semantic_hash(build_gate_result_semantic_payload(result)),
    )
```

Use domain-separated SHA-256, `hmac.compare_digest`, discriminated typed metric rules/values, `extra="forbid"`, and Redactor defense-in-depth. Baseline verification rejects failed/error/skipped accepted state and non-zero hard safety metrics.

- [x] **Step 4: Run GREEN**

Run: `python -m pytest tests/test_eval_gate_contracts.py`

Expected: all contract/hash/tamper tests pass.

### Task 2: Pure Regression Gate Engine

**Files:**
- Create: `minicode/eval/gate_engine.py`
- Modify: `minicode/eval/__init__.py`
- Test: `tests/test_eval_gate_engine.py`

**Interfaces:**
- Consumes: verified `EvalGatePolicyV1`, `EvalBaselineV1`, and `EvalReportV1`.
- Produces: `RegressionGateEngine.evaluate(policy, baseline, current) -> EvalGateResultV1`.

- [x] **Step 1: Write failing decision tests**

```python
def test_gate_decision_precedence_and_drift():
    assert evaluate(valid_inputs()).decision is GateDecision.GO
    assert evaluate(limitation_rule_inputs()).decision is GateDecision.GO_WITH_LIMITATIONS
    assert evaluate(hard_regression_inputs()).decision is GateDecision.NO_GO
    result = evaluate(blocked_no_go_limitation_inputs())
    assert result.decision is GateDecision.BLOCKED
```

Cover baseline drift, scope drift, report tamper, missing required checks, required SKIPPED/ERROR, fixed Recovery/Tool/Runtime security invariants, exact rational comparisons, and deterministic finding ordering.

- [x] **Step 2: Run RED**

Run: `python -m pytest tests/test_eval_gate_engine.py`

Expected: import/API failure because the engine does not exist.

- [x] **Step 3: Implement the pure engine**

```python
class RegressionGateEngine:
    def evaluate(
        self,
        policy: EvalGatePolicyV1,
        baseline: EvalBaselineV1,
        current: EvalReportV1,
    ) -> EvalGateResultV1:
        verify_eval_gate_policy(policy)
        verify_eval_baseline(baseline)
        verify_eval_report(current)
        findings = _collect_gate_findings(policy, baseline, current)
        return build_eval_gate_result(policy, baseline, current, findings)
```

Verify each input, collect all stable findings, enforce hard invariants before policy outcomes, compare ratios by cross multiplication, and derive decision only after all findings are sorted. Never short-circuit in a way that hides a higher-priority finding.

- [x] **Step 4: Run GREEN**

Run: `python -m pytest tests/test_eval_gate_engine.py`

Expected: GO/10-class/NO_GO/BLOCKED, drift, tamper, invariant, and precedence tests pass.

### Task 3: Safe Gate I/O and CLI

**Files:**
- Create: `minicode/eval/gate_io.py`
- Modify: `minicode/cli.py`
- Modify: `minicode/eval/__init__.py`
- Test: `tests/test_eval_gate_io.py`
- Test: `tests/test_eval_gate_cli.py`

**Interfaces:**
- Consumes: encoded strict Gate policy/baseline/result and existing `read_eval_report`.
- Produces: bounded no-follow readers, explicit safe Gate result writer, `eval gate`, and `verify-gate-result`.

- [x] **Step 1: Write failing I/O and CLI tests**

```python
def test_eval_gate_requires_output_and_maps_decision_exit_codes(tmp_path):
    assert invoke_gate_without_output().exit_code == 2
    assert invoke_gate(GO).exit_code == 0
    assert invoke_gate(GO_WITH_LIMITATIONS).exit_code == 10
    assert invoke_gate(NO_GO).exit_code == 20
    assert invoke_gate(BLOCKED).exit_code == 30
```

Also cover symlink parent/target rejection, existing output rejection, no-follow input, report tamper exit `4`, result read-after-write verification, and `verify-gate-result`.

- [x] **Step 2: Run RED**

Run: `python -m pytest tests/test_eval_gate_io.py tests/test_eval_gate_cli.py`

Expected: missing Gate I/O/CLI APIs.

- [x] **Step 3: Implement safe readers/writer and commands**

```text
minicode eval gate <current-report> --policy <policy> --baseline <baseline>
  --workspace <workspace> --output <relative-result>
minicode eval verify-gate-result <result>
```

Reuse the established C2.3 descriptor/no-follow, bounded-read, `0600`, fsync, atomic no-replace, and post-write verification behavior without changing report semantics. Persist the result before returning its decision exit code.

- [x] **Step 4: Run GREEN**

Run: `python -m pytest tests/test_eval_gate_io.py tests/test_eval_gate_cli.py`

Expected: all path-safety, tamper, persistence, verification, and exit-code tests pass.

### Task 4: Documentation, Regression Verification, and Commit

**Files:**
- Create: `P1C24_REGRESSION_GATE.md`
- Modify: `README.md`
- Modify: `docs/superpowers/plans/2026-07-14-p1c24-regression-gate.md`

**Interfaces:**
- Consumes: finished implementation and verified command output.
- Produces: exact contract/boundary/verification handoff.

- [x] **Step 1: Document contracts and boundaries**

Document decision semantics, policy/baseline/result identity, hard invariants, CLI exit codes, security guarantees, and explicit C2.5/P1-B2 exclusions. Do not claim baseline lifecycle support.

- [x] **Step 2: Run focused and regression verification**

Run Gate focused tests, all C2 Eval tests, P0/P1 authority/security regressions, then `python -m pytest`.

Expected: zero failures.

- [x] **Step 3: Run artifact verification**

Run `python -m compileall -q minicode tests`, isolated-source `python -m build`, deterministic Gate smoke, tamper smoke, `git diff --check`, and final clean-scope review.

- [x] **Step 4: Stage explicit paths and commit**

```bash
git add README.md P1C24_REGRESSION_GATE.md \
  docs/superpowers/plans/2026-07-14-p1c24-regression-gate.md \
  minicode/cli.py minicode/eval/__init__.py \
  minicode/eval/gate_contracts.py minicode/eval/gate_engine.py \
  minicode/eval/gate_io.py tests/test_eval_gate_contracts.py \
  tests/test_eval_gate_engine.py tests/test_eval_gate_io.py \
  tests/test_eval_gate_cli.py
git commit -m "feat(eval): add deterministic regression gate"
```

Do not push, merge, start C2.5, or enter P1-B2.
