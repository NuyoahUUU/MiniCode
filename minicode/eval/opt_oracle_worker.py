"""Isolated worker for evaluating an optimization solver inside a sandbox."""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any


def _load_solve(solver_path: Path):
    spec = importlib.util.spec_from_file_location("minicode_candidate_solver", solver_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load solver module from {solver_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    solve = getattr(module, "solve", None)
    if not callable(solve):
        raise RuntimeError("solver.py must define a callable solve(instance) function")
    return solve


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        sys.stderr.write("Usage: opt_oracle_worker <payload_json>\n")
        return 2
    try:
        payload = json.loads(args[0])
        solver_rel = str(payload.get("solver_path", "solver.py"))
        instances = list(payload["instances"])
    except Exception as exc:
        sys.stderr.write(f"Invalid worker payload: {exc}\n")
        return 2

    workspace = Path.cwd().resolve()
    solver_path = (workspace / solver_rel).resolve()
    try:
        solver_path.relative_to(workspace)
    except ValueError:
        sys.stderr.write("solver_path escapes workspace\n")
        return 2

    try:
        solve = _load_solve(solver_path)
    except Exception as exc:
        output = {
            "load_error": f"{type(exc).__name__}: {exc}",
            "results": [],
        }
        sys.stdout.write(json.dumps(output, separators=(",", ":")))
        return 0

    results: list[dict[str, Any]] = []
    for instance in instances:
        instance_id = str(instance.get("instance_id", "unknown"))
        started = time.perf_counter()
        try:
            solution = solve(instance)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            results.append(
                {
                    "instance_id": instance_id,
                    "ok": True,
                    "solution": solution,
                    "runtime_ms": round(elapsed_ms, 4),
                    "error": None,
                }
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            results.append(
                {
                    "instance_id": instance_id,
                    "ok": False,
                    "solution": None,
                    "runtime_ms": round(elapsed_ms, 4),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    sys.stdout.write(json.dumps({"load_error": None, "results": results}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
