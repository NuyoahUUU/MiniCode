# Semantic `list_files` No-Progress Detection Design

## Status

Design approved. Implementation is pending review of this written specification.

## Problem

A live Kimi `/summary` run repeatedly called `list_files` against the same
workspace while varying `path`, `max_files`, and `include_hidden`. The calls
returned overlapping file catalogs without driving the task toward `read_file`,
`grep_code`, or a final answer.

The current `PlannerState.unchanged_read_only_observation()` detects only calls
whose normalized argument fingerprint and observation fingerprint are identical.
Changing a non-essential listing option therefore resets progress detection even
when the latest call discovers no new files.

## Scope

This change is intentionally narrow:

- preserve the existing Agent Loop, Skill rerouting, Tool authorization, and
  termination flow;
- add semantic information-gain detection only for successful, read-only
  `list_files` observations;
- strengthen the built-in `repo_summary` instructions so the model advances from
  discovery to inspection and synthesis;
- keep all existing generic exact-fingerprint detection unchanged;
- do not add Tool suppression, a second planner, MCP, retries, or another model
  call.

## Semantic detection

`PlannerState` will normalize each `list_files.path` relative to the workspace
using the existing path normalization function. It will read the returned file
list from `ToolResult.data["files"]`.

For the latest successful `list_files` call:

1. collect earlier successful `list_files` calls for the same normalized path;
2. build the union of files already observed before the latest call;
3. treat the latest call as redundant only when its returned file set adds no
   path to that prior union;
4. count redundant calls for that same normalized path;
5. emit the existing `NoProgressSignal` after two redundant calls following the
   initial informative listing, matching the current three-observation guard.

The semantic signal uses a stable fingerprint derived from the normalized path
and accumulated file set. It does not depend on `max_files` or `include_hidden`.
If a later call discovers any new path, the redundant-call count resets from
that new information frontier.

Missing, malformed, unsuccessful, denied, or non-list observations do not enter
this semantic path and continue through the existing generic logic.

## Skill instruction

The built-in `repo_summary` instructions will explicitly require this sequence:

1. list the root tree once;
2. read project rules, dependency metadata, entrypoints, and representative
   tests as needed;
3. use `grep_code` for focused symbol location rather than relisting the tree;
4. load the summary template only when useful;
5. produce the final answer when sufficient evidence is available.

The instruction guides Kimi but is not treated as a security control. Runtime
no-progress detection remains the enforcement boundary.

## Tests

Test-first coverage will include:

- three `list_files` calls to `.` with varied absolute/relative paths and
  different listing options but no new returned files trigger a signal;
- a call that adds a previously unseen file does not trigger the signal;
- malformed or failed results do not create a semantic signal;
- existing identical-call detection and dynamic Skill rerouting tests remain
  unchanged and pass;
- generated `repo_summary/SKILL.md` contains the progression instruction;
- the complete pytest suite passes;
- a live Kimi `/summary --no-memory` smoke is rerun and reported separately from
  deterministic test results.

## Acceptance criteria

- Kimi cannot evade `list_files` no-progress detection merely by changing
  `max_files`, `include_hidden`, or absolute versus workspace-relative path.
- New file information resets semantic redundancy detection.
- No Tool is invoked outside existing Collaboration, Risk, Permission, Approval,
  and ToolExecutor review.
- Failure still writes Trace only and never long-term Memory.
- The full deterministic suite passes.
- Live Kimi smoke status is reported truthfully even if provider behavior remains
  nondeterministic.
