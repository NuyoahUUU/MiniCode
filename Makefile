SHELL := /bin/bash

.PHONY: install test demo clean

install:
	python -m pip install -e ".[dev]"

test:
	pytest

demo:
	@set -euo pipefail; \
	tmp_dir=$$(mktemp -d); \
	cp -R examples/buggy_project "$$tmp_dir/buggy_project"; \
	cd "$$tmp_dir/buggy_project"; \
	git init >/dev/null; \
	git add .; \
	echo "Demo workspace: $$tmp_dir/buggy_project"; \
	echo "Step 1: verify the project starts with a failing pytest suite"; \
	if python -m pytest -q >/tmp/minicode_demo_before.log 2>&1; then \
		echo "Expected the demo project to fail before repair, but it passed."; \
		cat /tmp/minicode_demo_before.log; \
		exit 1; \
	else \
		grep -E "failed|passed" /tmp/minicode_demo_before.log | tail -n 1; \
	fi; \
	echo ""; \
	echo "Step 2: run MiniCode repair loop"; \
	minicode run "fix failing pytest" --yes; \
	echo ""; \
	echo "Step 3: verify pytest now passes"; \
	python -m pytest -q; \
	echo ""; \
	echo "Artifacts:"; \
	minicode artifacts list; \
	echo ""; \
	echo "Memories:"; \
	minicode memory list

clean:
	rm -rf .minicode .pytest_cache minicode.egg-info build dist
	find . -type d -name '__pycache__' -prune -exec rm -rf {} +
	find . -type f -name '*.pyc' -delete
