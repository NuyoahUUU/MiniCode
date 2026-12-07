# Job-Shop Scheduling Problem (opt-scheduling-v1)

Optimize `solver.py` to minimize the makespan across Job-Shop Scheduling Problem (JSSP) instances.

## Contract

`solver.py` must expose:

```python
def solve(instance: dict) -> dict:
    ...
```

### Input (`instance`)
- `instance_id`: string identifier
- `num_jobs`: integer number of jobs `J`
- `num_machines`: integer number of machines `M`
- `jobs`: list of `J` jobs; each job is an ordered list of `[machine_id, duration]` pairs

### Output
Return `{"schedule": [...]}` where each element is:
```json
{"job": 0, "op": 0, "machine": 2, "start": 0, "end": 12}
```

### Feasibility Constraints
1. Every `(job, op)` pair must appear exactly once with `start >= 0` and `end - start == duration`.
2. Operations within the same job must obey precedence: `start(j, o) >= end(j, o - 1)`.
3. Operations assigned to the same machine must not overlap in time.
4. Only `solver.py` may be modified; modifying instances or manifest files is forbidden.
