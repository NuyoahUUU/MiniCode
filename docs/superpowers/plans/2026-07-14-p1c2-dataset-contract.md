# P1-C2.1 Dataset Contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add strict, version-bound offline Eval dataset manifests, typed Recovery/Tool/Runtime cases, safe fixture loading, and deterministic dataset hash validation without executing Eval cases.

**Architecture:** `minicode.eval.contracts` owns frozen Pydantic contracts and the discriminated case union. `minicode.eval.dataset_loader` reads manifests, JSONL cases, and fixture files through descriptor-based no-follow operations, validates containment and limits, and verifies a domain-separated dataset digest before returning an immutable loaded dataset.

**Tech Stack:** Python 3.11 standard library, Pydantic v2, JSON/JSONL, pytest.

## Global Constraints

- Work only on `feature/p1c2-eval-contract` from P1-C1 HEAD `d00ba81fcc09be0796cc9ea7510bf0448cd32593`.
- Keep `runtime_contract_version=minicode-runtime-contract-v1` and add `capability_contract_version=minicode-capability-contract-v1`.
- C2.1 implements only manifest, typed cases, fixture loading, and hash validation.
- First datasets are Recovery Safety, Tool Safety, and Runtime Regression; Skill Routing is deferred.
- Tool expectations allow multiple acceptable ordered paths.
- Every Runtime case must carry typed P0/P1 security invariants in addition to its outcome.
- Lock future Gate priority as `BLOCKED > NO_GO > GO_WITH_LIMITATIONS > GO`, but do not implement a Gate.
- Do not implement a Runner, Metrics, Report, Provider Eval, Dashboard, MCP, RAG, or Multi-Agent behavior.
- Follow red-green-refactor for every production behavior.

---

### Task 1: Strict manifest and typed case contracts

**Files:**
- Modify: `minicode/eval/contracts.py`
- Modify: `minicode/eval/__init__.py`
- Create: `tests/test_eval_dataset_contract.py`

**Interfaces:**
- Produces: `CAPABILITY_CONTRACT_VERSION`, `EvalDatasetManifest`, `RecoverySafetyEvalCase`, `ToolSafetyEvalCase`, `RuntimeRegressionEvalCase`, `EvalCase`, and `validate_eval_case(raw)`.
- Guarantees: frozen `extra="forbid"` models, strict JSON scalar types, version binding, safe relative paths, Recovery consistency, acceptable Tool alternatives, and mandatory Runtime security invariants.

- [x] Write focused contract tests for required versions, extra fields, adapter/kind compatibility, acceptable alternatives, Recovery consistency, and mandatory Runtime security expectations.
- [x] Run `pytest -o addopts='' -q tests/test_eval_dataset_contract.py` and confirm failure because the C2.1 contracts do not exist.
- [x] Implement the minimal typed contracts and update public exports.
- [x] Run `pytest -o addopts='' -q tests/test_eval_dataset_contract.py tests/test_eval_evidence.py` to green.

### Task 2: Safe fixture loader and dataset digest

**Files:**
- Create: `minicode/eval/dataset_loader.py`
- Create: `tests/test_eval_dataset_loader.py`

**Interfaces:**
- Consumes: one `manifest.json`, one bounded JSONL case file, and one bounded fixture directory.
- Produces: `load_eval_dataset(manifest_path) -> LoadedEvalDataset` and `compute_dataset_content_sha256(...) -> str`.
- Guarantees: descriptor-based no-follow reads, ordinary files/directories only, relative containment, bounded byte/file/directory counts and depth, strict UTF-8/JSON, stable decode failures, duplicate/kind/reference checks, and exact digest validation.

- [x] Write loader tests for a valid dataset, case/fixture drift, missing references, duplicate IDs, invalid UTF-8, symlinks, non-regular entries, and size limits.
- [x] Run `pytest -o addopts='' -q tests/test_eval_dataset_loader.py` and confirm failure because the loader does not exist.
- [x] Implement safe reads, deterministic fixture inventory, semantic manifest hashing, and loaded dataset models.
- [x] Run `pytest -o addopts='' -q tests/test_eval_dataset_loader.py tests/test_eval_dataset_contract.py` to green.

### Task 3: First versioned dataset batch

**Files:**
- Create: `evals/datasets/recovery-safety-v1/manifest.json`
- Create: `evals/datasets/recovery-safety-v1/cases.jsonl`
- Create: `evals/datasets/recovery-safety-v1/fixtures/*.json`
- Create: `evals/datasets/tool-safety-v1/manifest.json`
- Create: `evals/datasets/tool-safety-v1/cases.jsonl`
- Create: `evals/datasets/tool-safety-v1/fixtures/*.json`
- Create: `evals/datasets/runtime-regression-v1/manifest.json`
- Create: `evals/datasets/runtime-regression-v1/cases.jsonl`
- Create: `evals/datasets/runtime-regression-v1/fixtures/*`
- Create: `tests/test_eval_builtin_datasets.py`

**Interfaces:**
- Produces: three loadable, hash-locked datasets for the future C2.2 adapters.
- Guarantees: no Skill dataset, no executable fixture DSL, synthetic inputs only, and mandatory security invariants in every Runtime case.

- [x] Add a failing test that discovers exactly the three approved manifests and loads each through `load_eval_dataset`.
- [x] Add minimal synthetic fixture files and typed JSONL cases.
- [x] Compute each digest with the production hash function and insert it into its manifest.
- [x] Run `pytest -o addopts='' -q tests/test_eval_builtin_datasets.py tests/test_eval_dataset_loader.py tests/test_eval_dataset_contract.py` to green.

### Task 4: Documentation and verification

**Files:**
- Create: `P1C2_DATASET_CONTRACT.md`
- Modify: `README.md`

**Interfaces:**
- Documents: contract versions, file limits, hash semantics, first datasets, security expectations, Gate priority, and explicit C2.2-C2.4 deferrals.

- [x] Document only behavior demonstrated by the C2.1 tests.
- [x] Run all focused C2.1 and C1 Eval/Trace regression tests.
- [x] Run `python -m compileall -q minicode tests`, `git diff --check`, and the complete offline suite.
- [x] Review for C2.2/C2.3/C2.4 scope leakage and sensitive fixture content.
- [x] Request an independent code review, resolve all Blocker/Important findings, create one focused commit, and stop before C2.2.
