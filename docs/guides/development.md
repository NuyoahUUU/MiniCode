# Development Guide

Install the editable package with development dependencies:

```bash
python -m pip install -e ".[dev]"
```

Run checks from the repository root:

```bash
python -m compileall -q minicode tests
python -m pytest -q
python -m minicode --help
```

The project is offline by default. Tests marked `live_provider`, `e2e_claude`,
or related provider markers require explicit configuration and are excluded from
the normal deterministic release gate.

Do not commit `.env.local`, `.minicode/`, `reports/`, `output/`, build products,
or Python caches. Keep new canonical Eval datasets under `evals/` with complete
manifests, stable digests, and matching tests.
