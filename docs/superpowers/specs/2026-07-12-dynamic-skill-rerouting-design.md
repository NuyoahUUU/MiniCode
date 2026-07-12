# MiniCode Dynamic Skill Rerouting Design

## Scope

This phase adds one bounded runtime reroute after deterministic no-progress and
repairs stale generated built-in Skill files. It does not add MCP, Embeddings,
asyncio, a second Agent Loop, arbitrary replanning, or permission escalation.

## Built-in Skill synchronization

Built-in Skill files remain materialized under `.minicode/skills`. A generated
manifest at `.minicode/builtin-skills-lock.json` records the content hash last
written by MiniCode for every built-in Skill.

- Missing built-ins are written and recorded.
- A built-in file is refreshed only when its current hash equals the previously
  recorded generated hash.
- An existing file whose content differs from the recorded hash is user-managed
  and is never overwritten.
- The known pre-manifest `fix_pytest` definition that differs only by the missing
  `grep_code` tool is migrated once and then recorded.
- Symlink and workspace-boundary checks remain fail-closed.

This fixes generated-file drift without silently destroying workspace
customizations.

## Reroute trigger and policy

`SkillReroutePolicy` is a pure decision component. It permits rerouting only
when all conditions hold:

1. `PlannerState` produced `no_progress_unchanged_observation`.
2. A Skill is active.
3. No collaboration or permission denial occurred.
4. No reroute has already been attempted in this Run.
5. At least one Agent Loop step remains.

Permission denial, collaboration denial, invalid ToolCall, Tool failure, and
pytest quality-gate failure never trigger rerouting. A Run gets at most one
reroute attempt, whether it succeeds or fails.

## Candidate selection

The reroute candidate catalog excludes every attempted Skill. The routing task
contains the original task, a bounded no-progress reason, the repeated Tool
name, and the latest bounded Observation. Kimi selects from the remaining
compact catalog when available; the existing lexical router remains the
offline/unavailable fallback. An empty catalog, null selection, invalid
selection, or selection of an attempted Skill rejects the reroute and preserves
the existing no-progress failure.

## Activation and continuation

On a valid different Skill:

- load its full `SkillDefinition`;
- recompute declared/available Tool authorization;
- create a fresh `CollaborationPlan` and reset its stage index to `-1`;
- retrieve Memory for the original task under the new active Skill;
- retain existing Agent Steps and Observations;
- continue at the next ordinary Agent Loop step;
- keep `ToolExecutor`, `SecurityPolicy`, `PermissionBroker`, and approval rules
  unchanged.

Trace records `skill_reroute_requested`, `skill_reroute_selected`, or
`skill_reroute_rejected` with old/new Skill, trigger step, route source, and
bounded reason. The final `AgentRun` reports the final active Skill.

## Model-call identity

Model-backed initial routing and rerouting each receive their own
`model_call_id` with role `router`. Offline lexical routing does not fabricate a
model-call identity. Executor calls keep their existing per-step
`model_call_id`; router calls never become parents of ToolCalls.

## Compatibility

No reroute is attempted for normal final answers, no-Skill conversation,
permission denial, collaboration denial, or runs without remaining steps. The
existing no-progress failure remains the fallback outcome. `fix_pytest` still
requires its final pytest result and collaboration gates to pass before success,
and failed runs never write long-term Memory.
