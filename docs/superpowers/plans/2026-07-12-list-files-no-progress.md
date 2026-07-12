# Semantic `list_files` No-Progress Detection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Detect repeated workspace listings that add no new files despite argument variations, and guide `repo_summary` toward reading evidence and producing a final answer.

**Architecture:** Extend the existing `PlannerState` with one private semantic detector for successful `list_files` results. Keep the generic exact call/observation fingerprint guard unchanged, and update only the managed built-in `repo_summary` instructions.

**Tech Stack:** Python 3.11+, Pydantic models already in the project, pytest.

## Global Constraints

- Preserve the existing Agent Loop, Skill rerouting, Tool authorization, and termination flow.
- Do not add Tool suppression, a second planner, MCP, retries, asyncio, or another model call.
- Test first and observe the regression test fail before changing production code.
- Do not commit or create a branch unless the user explicitly requests it.

---

### Task 1: Add semantic listing progress tests

**Files:**
- Create: `tests/test_agent_planner.py`
- Use: `minicode/agent/models.py`
- Use: `minicode/tools/registry.py`

**Interfaces:**
- Consumes: `PlannerState(steps).unchanged_read_only_observation(registry, workspace)`.
- Produces: regression evidence for varied arguments, information reset, and malformed/failed results.

- [ ] **Step 1: Add a helper that builds real `AgentStep` values**

```python
def listing_step(index, *, path, files, max_files=120, include_hidden=False, ok=True):
    return AgentStep(
        index=index,
        thought="inspect",
        tool_call=ToolCall(
            name="list_files",
            arguments={
                "path": path,
                "max_files": max_files,
                "include_hidden": include_hidden,
            },
        ),
        tool_result=ToolResult(
            name="list_files",
            ok=ok,
            content="\n".join(files),
            data={"files": files},
            error=None if ok else "failed",
        ),
    )
```

- [ ] **Step 2: Add the failing varied-arguments test**

Create three successful listings for the same normalized workspace path:

```python
steps = [
    listing_step(1, path=".", files=["README.md", "minicode/main.py"], max_files=200),
    listing_step(2, path=str(tmp_path), files=["README.md"], max_files=120),
    listing_step(
        3,
        path=".",
        files=["README.md", "minicode/main.py"],
        max_files=1000,
        include_hidden=True,
    ),
]
signal = PlannerState(steps).unchanged_read_only_observation(
    create_default_registry(), tmp_path
)
assert signal is not None
assert signal.tool_name == "list_files"
assert signal.prior_step == 1
assert signal.current_step == 3
```

- [ ] **Step 3: Add information-reset and invalid-result tests**

Verify that a newly observed file resets semantic redundancy, and that missing
`data["files"]` or unsuccessful results do not enter the semantic detector.

- [ ] **Step 4: Run the new tests and verify RED**

Run:

```bash
python -m pytest tests/test_agent_planner.py -q -o addopts='' -p no:cacheprovider
```

Expected: the varied-arguments test fails because the current exact argument
fingerprint treats each listing as different.

---

### Task 2: Implement semantic information-gain detection

**Files:**
- Modify: `minicode/agent/planner.py`
- Test: `tests/test_agent_planner.py`
- Regression: `tests/test_agent.py`

**Interfaces:**
- Consumes: successful `AgentStep` entries whose Tool result contains `data["files"]: list[str]`.
- Produces: `NoProgressSignal | None` through the existing public method.

- [ ] **Step 1: Call a private semantic detector before generic exact matching**

At the beginning of `unchanged_read_only_observation()`, after existing latest
call/result/read-only validation, call:

```python
semantic_signal = self._unchanged_list_files_observation(workspace)
if semantic_signal is not None:
    return semantic_signal
```

- [ ] **Step 2: Implement the private detector**

The method must:

```python
def _unchanged_list_files_observation(
    self,
    workspace: Path,
) -> NoProgressSignal | None:
```

- require the latest call to be a successful `list_files` result;
- normalize each matching call's path with `_normalize_workspace_path`;
- ignore entries whose `data["files"]` is not `list[str]`;
- maintain an accumulated set and a `redundant_steps` list;
- clear `redundant_steps` whenever a call adds a new file;
- return after two consecutive redundant calls;
- derive stable fingerprints from `{tool, path}` and the sorted accumulated file set.

- [ ] **Step 3: Run planner and existing no-progress tests**

```bash
python -m pytest tests/test_agent_planner.py tests/test_agent.py -q -o addopts='' -p no:cacheprovider
```

Expected: all selected tests pass, including the existing exact-fingerprint and
dynamic rerouting tests.

---

### Task 3: Strengthen managed `repo_summary` instructions

**Files:**
- Modify: `minicode/skills/builtin.py`
- Modify: `tests/test_skills.py`

**Interfaces:**
- Consumes: existing `BUILTIN_INSTRUCTIONS["repo_summary"]` materialization.
- Produces: a managed `SKILL.md` that tells the model to list once, inspect files, and finish.

- [ ] **Step 1: Add a failing instruction materialization test**

Add a test that initializes `SkillRegistry(tmp_path)`, loads `repo_summary`, and
asserts its instructions contain all three requirements:

```python
assert "List the workspace root once" in skill.instructions
assert "read_file" in skill.instructions
assert "Do not relist" in skill.instructions
```

- [ ] **Step 2: Run the focused test and verify RED**

```bash
python -m pytest tests/test_skills.py -q -o addopts='' -p no:cacheprovider
```

Expected: the new instruction assertion fails.

- [ ] **Step 3: Update the built-in instructions minimally**

Replace the opening paragraph with an explicit sequence that lists the root once,
reads project rules/dependencies/entrypoints/tests, uses `grep_code` for focused
location, loads the template only when useful, and then produces the final answer.

- [ ] **Step 4: Run the focused Skill tests**

```bash
python -m pytest tests/test_skills.py -q -o addopts='' -p no:cacheprovider
```

Expected: all Skill tests pass.

---

### Task 4: Verify the complete behavior

**Files:**
- Verify only; no new production files.

**Interfaces:**
- Consumes: Tasks 1-3.
- Produces: deterministic and live verification evidence.

- [ ] **Step 1: Run the complete deterministic suite**

```bash
python -m pytest -q -o addopts='' -p no:cacheprovider
```

Expected: all tests pass with a count greater than the previous 313-test baseline.

- [ ] **Step 2: Run a live Kimi summary without Memory writes**

```bash
python -m minicode run "/summary" --workspace . --no-memory
```

Expected: Kimi either advances to `read_file`/`grep_code` and returns a grounded
final answer, or Runtime stops after semantic no-progress detection. Report this
live result separately; do not convert provider nondeterminism into a passing
deterministic claim.

- [ ] **Step 3: Inspect Trace and confirm failure-memory hygiene**

For a failed live run, verify `run_finished.success=false`, the typed failure
reason, and the absence of `memories_written`. For a successful run, verify the
Tool sequence and final answer are trace-backed.

- [ ] **Step 4: Run diff validation**

```bash
git diff --check -- minicode/agent/planner.py minicode/skills/builtin.py tests/test_agent_planner.py tests/test_skills.py
```

Expected: no whitespace errors.
