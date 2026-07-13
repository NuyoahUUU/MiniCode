from __future__ import annotations

import json
import errno
import multiprocessing
import os
import stat
from pathlib import Path

import pytest

from minicode.runtime.run_lease import (
    RunLeaseAcquireError,
    RunLeaseBackend,
    RunLeaseCheckpointEvidence,
    RunLeaseManager,
    RunLeaseStatus,
)


def _hold_lease(
    workspace: str,
    run_id: str,
    ready: multiprocessing.Queue,
    release: multiprocessing.Event,
) -> None:
    lease = RunLeaseManager(Path(workspace)).acquire(run_id)
    ready.put(lease.evidence.model_dump(mode="json"))
    release.wait(20)
    lease.release()


def _compete_for_lease(
    workspace: str,
    run_id: str,
    start: multiprocessing.Event,
    results: multiprocessing.Queue,
    release: multiprocessing.Event,
) -> None:
    start.wait(20)
    try:
        lease = RunLeaseManager(Path(workspace)).acquire(run_id)
    except RunLeaseAcquireError as exc:
        results.put(("blocked", exc.code))
        return
    results.put(("acquired", lease.evidence.lease_instance_id))
    release.wait(20)
    lease.release()


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock behavior")
def test_posix_lease_acquire_release_and_file_contract(tmp_path):
    manager = RunLeaseManager(tmp_path)
    lease = manager.acquire("run_lease_unit")

    assert manager.capabilities().backend is RunLeaseBackend.POSIX_FLOCK
    assert manager.capabilities().process_death_releases_lease is True
    assert manager.inspect("run_lease_unit", lease.evidence).status is RunLeaseStatus.ACTIVE
    lease_path = tmp_path / ".minicode" / "leases" / "run_lease_unit.lock"
    assert stat.S_IMODE(lease_path.stat().st_mode) == 0o600
    assert "synthetic-secret" not in lease_path.read_text(encoding="utf-8")

    lease.release()
    guard = manager.inspect("run_lease_unit", lease.evidence)
    try:
        assert guard.status is RunLeaseStatus.INACTIVE
        assert guard.revalidate() is RunLeaseStatus.INACTIVE
    finally:
        guard.close()


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock behavior")
def test_duplicate_acquire_fails_closed(tmp_path):
    manager = RunLeaseManager(tmp_path)
    lease = manager.acquire("run_duplicate")
    try:
        with pytest.raises(RunLeaseAcquireError) as duplicate:
            manager.acquire("run_duplicate")
        assert duplicate.value.code == "run_lease_already_active"
    finally:
        lease.release()


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock behavior")
def test_child_process_activity_and_process_death_release(tmp_path):
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    release = context.Event()
    child = context.Process(
        target=_hold_lease,
        args=(str(tmp_path), "run_child", ready, release),
    )
    child.start()
    evidence_data = ready.get(timeout=20)
    manager = RunLeaseManager(tmp_path)
    evidence = RunLeaseCheckpointEvidence.model_validate(evidence_data)

    assert manager.inspect("run_child", evidence).status is RunLeaseStatus.ACTIVE

    child.terminate()
    child.join(timeout=20)
    assert not child.is_alive()
    guard = manager.inspect("run_child", evidence)
    try:
        assert guard.status is RunLeaseStatus.INACTIVE
    finally:
        guard.close()


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock behavior")
def test_two_processes_competing_have_exactly_one_winner(tmp_path):
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    release = context.Event()
    results = context.Queue()
    processes = [
        context.Process(
            target=_compete_for_lease,
            args=(str(tmp_path), "run_compete", start, results, release),
        )
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    start.set()
    outcomes = [results.get(timeout=20) for _ in processes]
    release.set()
    for process in processes:
        process.join(timeout=20)

    assert sorted(item[0] for item in outcomes) == ["acquired", "blocked"]
    assert all(not process.is_alive() for process in processes)


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock behavior")
def test_missing_corrupt_and_symlink_lease_paths_are_unknown(tmp_path):
    manager = RunLeaseManager(tmp_path)
    lease = manager.acquire("run_invalid_path")
    evidence = lease.evidence
    lease.release()
    lease_path = tmp_path / ".minicode" / "leases" / "run_invalid_path.lock"

    lease_path.unlink()
    assert manager.inspect("run_invalid_path", evidence).status is RunLeaseStatus.UNKNOWN

    lease_path.write_text("not-json", encoding="utf-8")
    assert manager.inspect("run_invalid_path", evidence).status is RunLeaseStatus.UNKNOWN

    lease_path.unlink()
    target = tmp_path / "target.lock"
    target.write_text("{}", encoding="utf-8")
    lease_path.symlink_to(target)
    assert manager.inspect("run_invalid_path", evidence).status is RunLeaseStatus.UNKNOWN


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock behavior")
def test_non_contention_flock_error_is_unknown(tmp_path, monkeypatch):
    import minicode.runtime.run_lease as run_lease

    manager = RunLeaseManager(tmp_path)
    lease = manager.acquire("run_probe_error")
    evidence = lease.evidence
    lease.release()
    real_flock = run_lease.fcntl.flock

    def fail_probe(descriptor, operation):
        if operation & run_lease.fcntl.LOCK_NB:
            raise OSError(errno.EIO, "synthetic probe failure")
        return real_flock(descriptor, operation)

    monkeypatch.setattr(run_lease.fcntl, "flock", fail_probe)

    assert manager.inspect("run_probe_error", evidence).status is RunLeaseStatus.UNKNOWN


@pytest.mark.skipif(os.name != "posix", reason="POSIX flock behavior")
def test_old_locked_inode_replaced_at_path_is_unknown(tmp_path):
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    release = context.Event()
    child = context.Process(
        target=_hold_lease,
        args=(str(tmp_path), "run_replaced", ready, release),
    )
    child.start()
    evidence_data = ready.get(timeout=20)
    manager = RunLeaseManager(tmp_path)
    evidence = RunLeaseCheckpointEvidence.model_validate(evidence_data)
    lease_path = tmp_path / ".minicode" / "leases" / "run_replaced.lock"

    lease_path.unlink()
    lease_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "run_replaced",
                "lease_instance_id": evidence.lease_instance_id,
                "backend": "POSIX_FLOCK",
            }
        ),
        encoding="utf-8",
    )
    os.chmod(lease_path, 0o600)

    try:
        assert manager.inspect("run_replaced", evidence).status is RunLeaseStatus.UNKNOWN
    finally:
        release.set()
        child.join(timeout=20)


def test_unavailable_backend_reports_unknown_without_blocking_normal_runtime(
    tmp_path,
    monkeypatch,
):
    import minicode.runtime.run_lease as run_lease

    monkeypatch.setattr(run_lease, "fcntl", None)
    manager = RunLeaseManager(tmp_path)
    lease = manager.acquire("run_non_posix")

    assert lease.evidence.backend is RunLeaseBackend.UNAVAILABLE
    assert lease.evidence.recovery_capable is False
    assert manager.inspect("run_non_posix", lease.evidence).status is RunLeaseStatus.UNKNOWN
    lease.release()
