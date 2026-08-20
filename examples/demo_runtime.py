"""Run the deterministic repair flow and display Runtime-owned evidence."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minicode.agent.loop import Agent  # noqa: E402
from minicode.context.artifact_store import ArtifactStore  # noqa: E402
from minicode.memory.store import MemoryStore, SQLiteStore  # noqa: E402
from minicode.trace.validation import TelemetryValidationStatus  # noqa: E402


def _run_tests(workspace: Path) -> str:
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=workspace,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        print(completed.stdout, end="")
        print(completed.stderr, end="", file=sys.stderr)
        raise RuntimeError("The repaired demo workspace did not pass pytest.")
    return next(
        (line.strip() for line in reversed(completed.stdout.splitlines()) if line.strip()),
        "pytest passed",
    )


def main() -> int:
    source = ROOT / "examples" / "buggy_project"
    with tempfile.TemporaryDirectory(prefix="minicode-demo-") as raw_workspace:
        workspace = Path(raw_workspace) / "buggy_project"
        shutil.copytree(source, workspace)
        subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=workspace, check=True, capture_output=True)

        print(f"Demo workspace: {workspace}")
        print("Step 1: verify the project starts with a failing pytest suite")
        before = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=workspace,
            text=True,
            capture_output=True,
            check=False,
        )
        if before.returncode == 0:
            raise RuntimeError("The demo project unexpectedly passed before repair.")
        print(
            next(
                (line.strip() for line in reversed(before.stdout.splitlines()) if line.strip()),
                "initial pytest failed",
            )
        )

        print("Step 2: run MiniCode repair loop")
        agent = Agent.create(workspace)
        result = agent.run("fix failing pytest", approved=True)
        snapshot = agent.evidence_snapshot(result)

        print("Step 3: verify pytest now passes")
        test_summary = _run_tests(workspace)

        if not result.success:
            raise RuntimeError("The deterministic repair run did not succeed.")
        if not snapshot.checkpoint.valid:
            raise RuntimeError("Runtime checkpoint evidence is invalid.")
        if snapshot.telemetry is None or snapshot.telemetry.status is not TelemetryValidationStatus.PASSED:
            raise RuntimeError("Runtime telemetry evidence is unavailable or invalid.")

        store = SQLiteStore(workspace)
        store.initialize()
        artifacts = ArtifactStore(workspace, store).list()
        memories = MemoryStore(store).list_memory()
        print("Artifacts:")
        for artifact in artifacts:
            print(f"{artifact.id}\t{artifact.type}\t{artifact.summary}")
        print("Memories:")
        for memory in memories:
            print(f"{memory.id}\t{memory.memory_type}\t{memory.title}")

        print("Runtime Evidence")
        print("---------------")
        print(f"run_status: {snapshot.run.status.value}")
        print(f"tool_calls: {len(snapshot.tool_calls)}")
        print(f"artifacts: {len(snapshot.artifacts)}")
        print(f"checkpoint: {'verified' if snapshot.checkpoint.valid else 'invalid'}")
        print(f"terminal_reason: {snapshot.run.terminal_reason or '(none)'}")
        print(f"tests: {test_summary}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"demo_runtime failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
