"""Baseline Job-Shop Scheduling (JSSP) solver: Earliest-Available + SPT."""

from __future__ import annotations

from typing import Any


def solve(instance: dict[str, Any]) -> dict[str, Any]:
    """Schedule all job operations using a greedy Earliest-Available + SPT rule.

    Args:
        instance: Dictionary containing ``num_jobs``, ``num_machines``, and
            ``jobs`` (each job is a sequence of ``[machine_id, duration]`` pairs).

    Returns:
        Dictionary ``{"schedule": [{"job": j, "op": o, "machine": m, "start": s, "end": e}, ...]}``.
    """
    jobs: list[list[list[int]]] = instance["jobs"]
    num_jobs = int(instance["num_jobs"])
    num_machines = int(instance["num_machines"])

    next_op = [0] * num_jobs
    job_ready = [0] * num_jobs
    machine_ready = [0] * num_machines
    schedule: list[dict[str, int]] = []
    total_ops = sum(len(job) for job in jobs)

    while len(schedule) < total_ops:
        candidates: list[tuple[int, int, int, int, int, int]] = []
        for job_id in range(num_jobs):
            op_idx = next_op[job_id]
            if op_idx >= len(jobs[job_id]):
                continue
            machine_id, duration = jobs[job_id][op_idx]
            earliest_start = max(job_ready[job_id], machine_ready[machine_id])
            # Earliest-Available first, then Shortest Processing Time (SPT), then tie-break
            candidates.append(
                (earliest_start, duration, job_id, op_idx, machine_id, duration)
            )

        best_start, _, job_id, op_idx, machine_id, duration = min(candidates)
        end = best_start + duration
        schedule.append(
            {
                "job": job_id,
                "op": op_idx,
                "machine": machine_id,
                "start": best_start,
                "end": end,
            }
        )
        next_op[job_id] += 1
        job_ready[job_id] = end
        machine_ready[machine_id] = end

    return {"schedule": schedule}
