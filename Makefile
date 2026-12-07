SHELL := /bin/bash

.PHONY: install test demo demo-recovery eval ci clean

install:
	python -m pip install -e ".[dev]"

test:
	python -m pytest

demo:
	python examples/demo_runtime.py

demo-recovery:
	python examples/demo_recovery_safety.py

eval:
	@set -euo pipefail; \
	eval_workspace=$$(mktemp -d); \
	eval_workspace=$$(cd "$$eval_workspace" && pwd -P); \
	trap 'rm -rf "$$eval_workspace"' EXIT; \
	mkdir -p "$$eval_workspace/reports"; \
	python -m minicode eval run evals/core-safety-suite-v1.json \
		--workspace "$$eval_workspace" --output reports/core-safety.json; \
	python -m minicode eval verify-report \
		"$$eval_workspace/reports/core-safety.json"

# Local parity with .github/workflows/minicode-ci.yml: full deterministic
# regression, both frozen coding gates (GO=0, NO_GO/BLOCKED fail), and the
# provider-free benchmark audit chain. Composes existing commands only; no Eval
# semantics change.
ci: export MINICODE_RUN_LIVE_PROVIDER_TESTS := false
ci:
	MINICODE_LLM_ENABLED=false python -m minicode llm status | grep "Enabled: false"
	python -m compileall -q minicode tests
	$(MAKE) test
	@set -euo pipefail; \
	eval_workspace=$$(mktemp -d); \
	eval_workspace=$$(cd "$$eval_workspace" && pwd -P); \
	trap 'rm -rf "$$eval_workspace"' EXIT; \
	mkdir -p "$$eval_workspace/reports" "$$eval_workspace/gates"; \
	python -m minicode eval coding-regression evals/datasets/coding-task-v1/manifest.json \
		--workspace "$$eval_workspace" --output reports/coding.json; \
	python -m minicode eval verify-report \
		"$$eval_workspace/reports/coding.json"; \
	python -m minicode eval coding-gate "$$eval_workspace/reports/coding.json" \
		--policy evals/gates/coding-task-v1/policy.json \
		--baseline evals/gates/coding-task-v1/baseline.json \
		--workspace "$$eval_workspace" --output gates/gate-result.json; \
	python -m minicode eval verify-coding-gate-result \
		"$$eval_workspace/gates/gate-result.json"; \
	python -m minicode eval coding-regression evals/datasets/coding-task-v2/manifest.json \
		--workspace "$$eval_workspace" --output reports/coding-v2.json; \
	python -m minicode eval verify-report \
		"$$eval_workspace/reports/coding-v2.json"; \
	python -m minicode eval coding-gate "$$eval_workspace/reports/coding-v2.json" \
		--policy evals/gates/coding-task-v2/policy.json \
		--baseline evals/gates/coding-task-v2/baseline.json \
		--workspace "$$eval_workspace" --output gates/gate-result-v2.json; \
	python -m minicode eval verify-coding-gate-result \
		"$$eval_workspace/gates/gate-result-v2.json"; \
	python -m minicode eval coding-benchmark-validate evals/datasets/coding-task-v2/manifest.json \
		--workspace "$$eval_workspace" --output reports/benchmark-validation.json; \
	python -m minicode eval coding-budget-audit evals/datasets/coding-task-v2/manifest.json \
		--workspace "$$eval_workspace" --output reports/budget-audit.json; \
	python -m minicode eval memory-experiment-protocol evals/datasets/coding-task-v2/manifest.json \
		--workspace "$$eval_workspace" --output reports/memory-protocol.json

clean:
	rm -rf .minicode .pytest_cache minicode.egg-info build dist
	find . -type d -name '__pycache__' -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
