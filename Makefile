SHELL := /bin/bash

.PHONY: install test demo demo-recovery eval clean

install:
	python -m pip install -e ".[dev]"

test:
	pytest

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

clean:
	rm -rf .minicode .pytest_cache minicode.egg-info build dist
	find . -type d -name '__pycache__' -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
