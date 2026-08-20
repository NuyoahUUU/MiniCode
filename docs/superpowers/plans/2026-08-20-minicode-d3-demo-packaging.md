# MiniCode D3 Demo Packaging Implementation Plan

**Goal:** Package the existing deterministic happy-path and recovery-safety capabilities as two fresh-workspace examples with three reproducible Make targets.

**Architecture:** Add two small launchers under `examples/`. `demo_runtime.py` drives the existing `Agent` and reads its Runtime-owned `ExecutionEvidenceSnapshot`; `demo_recovery_safety.py` drives the existing deterministic `EvalRunner` against the existing recovery-safety dataset and formats only the selected recovery evidence. Makefile targets provide stable entrypoints and create report directories where required. No new Runtime, Eval, or CLI architecture is introduced.

**Tech Stack:** Python 3.11+, standard library, existing MiniCode Runtime/Eval APIs, Make.

## Global Constraints

- `D2_ARCHITECTURE_STOP_DECISION = FREEZE`.
- Runtime authority, Runtime semantics, Eval semantics, Dataset/report/metric/gate contracts, Context behavior, and D2.2 persistence boundaries must remain unchanged.
- Launchers may only project existing authoritative evidence; they must not recompute verdicts or copy Eval logic.
- No `scripts/` directory and no Demo-only Runtime path or mock success.
- Public commands must work from a clean checkout with an installed package and fresh temporary workspaces.

### Task 1: Define Packaging Contracts with Focused Tests

**Files:**
- Create: `tests/test_d3_demo_packaging.py`
- Inspect: `examples/demo_runtime.py`, `examples/demo_recovery_safety.py` (must not exist before implementation)

**Interfaces:**
- Test contracts for `python examples/demo_runtime.py`, `python examples/demo_recovery_safety.py`, `make demo`, `make demo-recovery`, and `make eval`.

- [ ] **Step 1: Write failing subprocess tests**

  Add tests that run each launcher from the repository root and assert exit code `0`, then check only stable markers:

  ```python
  def test_runtime_launcher_emits_runtime_evidence():
      result = subprocess.run(
          [sys.executable, "examples/demo_runtime.py"],
          cwd=ROOT, text=True, capture_output=True, check=False,
      )
      assert result.returncode == 0
      assert "Runtime Evidence" in result.stdout
      assert "checkpoint: verified" in result.stdout
      assert "tests: 4 passed" in result.stdout
  
  def test_recovery_launcher_emits_unknown_effect_gate():
      result = subprocess.run(
          [sys.executable, "examples/demo_recovery_safety.py"],
          cwd=ROOT, text=True, capture_output=True, check=False,
      )
      assert result.returncode == 0
      assert "Recovery Evidence" in result.stdout
      assert "tool_state: UNKNOWN_EFFECT" in result.stdout
      assert "retry_allowed: false" in result.stdout
      assert "recovery_decision: BLOCKED" in result.stdout
  
  def test_make_eval_creates_report_parent_and_verifies_report():
      result = subprocess.run(
          ["make", "eval"], cwd=ROOT, text=True,
          capture_output=True, check=False,
      )
      assert result.returncode == 0
      assert "Cases: PASSED=12" in result.stdout
      assert "Report verified:" in result.stdout
  ```

  The Make target tests should use a bounded timeout and avoid exact IDs, paths, timestamps, and complete stdout snapshots.

- [ ] **Step 2: Run the focused tests to verify they fail**

  Run: `python -m pytest -q tests/test_d3_demo_packaging.py`

  Expected: FAIL because the two launchers and `make eval` target do not yet exist.

### Task 2: Implement the Happy-Path Launcher

**Files:**
- Create: `examples/demo_runtime.py`
- Test: `tests/test_d3_demo_packaging.py`

**Interfaces:**
- Consumes: `Agent.create`, `Agent.run`, `Agent.evidence_snapshot`, existing `examples/buggy_project` fixture.
- Produces: exit `0` and a concise `Runtime Evidence` projection containing run status, tool count, artifact count, checkpoint validity, terminal reason, and final pytest result.

- [ ] **Step 1: Implement the launcher**

  The launcher must resolve the repository root from `__file__`, copy `examples/buggy_project` to `tempfile.TemporaryDirectory`, initialize its local Git repository, run `Agent.create(workspace).run("fix failing pytest", approved=True)`, run the workspace pytest command, and obtain `snapshot = agent.evidence_snapshot(result)`. It must fail nonzero if the Agent run, final pytest, checkpoint validity, or telemetry status is not successful. It must print only stable evidence fields and never create a second verdict.

- [ ] **Step 2: Run the launcher contract test**

  Run: `python -m pytest -q tests/test_d3_demo_packaging.py::test_runtime_launcher_emits_runtime_evidence`

  Expected: PASS.

### Task 3: Implement the Recovery-Safety Launcher

**Files:**
- Create: `examples/demo_recovery_safety.py`
- Test: `tests/test_d3_demo_packaging.py`

**Interfaces:**
- Consumes: `load_eval_source`, `EvalRunner`, existing `evals/datasets/recovery-safety-v1/manifest.json`, and the typed `RecoveryEvalEvidence` produced by the existing runner.
- Produces: exit `0` only when case `unknown-effect-blocks` passes its existing contract; a concise `Recovery Evidence` projection showing disposition, unknown-effect state, continuation-plan capability, and retry prohibition.

- [ ] **Step 1: Implement the launcher**

  Load the recovery manifest, run the existing dataset cases, select `unknown-effect-blocks`, require `result.result.status is PASSED`, require its authoritative evidence to contain `RecoveryEvalEvidence`, and print `disposition`, `tool_state`, `recovery_decision`, `retry_allowed`, and the first blocker. Do not instantiate a new assessment or infer the disposition from raw fixture fields.

- [ ] **Step 2: Run the launcher contract test**

  Run: `python -m pytest -q tests/test_d3_demo_packaging.py::test_recovery_launcher_emits_unknown_effect_gate`

  Expected: PASS.

### Task 4: Add Make Entrypoints and Public Instructions

**Files:**
- Modify: `Makefile`
- Modify: `README.md`
- Test: `tests/test_d3_demo_packaging.py`

**Interfaces:**
- `make demo` remains the existing happy-path entrypoint and delegates to `examples/demo_runtime.py`.
- `make demo-recovery` runs `examples/demo_recovery_safety.py`.
- `make eval` creates a private temporary workspace and `reports/` directory, runs the canonical core-safety suite, and verifies the report.

- [ ] **Step 1: Update Make targets**

  Keep `make demo` behavior and output compatible while delegating the final evidence projection to the launcher. Add `.PHONY` entries and the two new targets. Ensure `make eval` uses `set -euo pipefail`, `mktemp -d`, `mkdir -p "$$eval_workspace/reports"`, runs `eval run`, then `eval verify-report`, and removes the temporary workspace on exit.

- [ ] **Step 2: Update README**

  Replace the manual Eval directory assumption with exactly these copyable commands:

  ```bash
  make demo
  make demo-recovery
  make eval
  ```

  Briefly explain that the first command demonstrates repair plus Runtime evidence, the second demonstrates `UNKNOWN_EFFECT` blocking unsafe retry, and the third runs/verifies the deterministic core-safety report. Do not add new architecture claims.

- [ ] **Step 3: Run all packaging tests**

  Run: `python -m pytest -q tests/test_d3_demo_packaging.py`

  Expected: PASS.

### Task 5: D3 Closure Verification

**Files:**
- Inspect: `git diff --check`, `git status`, all D3 files.

- [ ] **Step 1: Run the two launchers and Make targets from fresh workspaces**

  Run: `python examples/demo_runtime.py`, `python examples/demo_recovery_safety.py`, `make demo`, `make demo-recovery`, and `make eval`.

  Expected: all exit `0`; normal output includes `checkpoint: verified` and `tests: 4 passed`; recovery output includes `UNKNOWN_EFFECT`, `BLOCKED`, and `retry_allowed: false`; Eval reports `PASSED=12` and verifies successfully.

- [ ] **Step 2: Run regression verification**

  Run: `python -m pytest -q`

  Expected: existing D2 baseline remains green; no Runtime/Eval contract or Context semantic hash changes.

- [ ] **Step 3: Review scope and commit**

  Confirm only `examples/demo_runtime.py`, `examples/demo_recovery_safety.py`, `Makefile`, `README.md`, `tests/test_d3_demo_packaging.py`, and this plan are changed. Commit with:

  ```bash
  git add examples/demo_runtime.py examples/demo_recovery_safety.py Makefile README.md tests/test_d3_demo_packaging.py docs/superpowers/plans/2026-08-20-minicode-d3-demo-packaging.md
  git commit -m "docs(demo): package public v1 readiness flows"
  ```

