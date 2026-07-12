# MiniCode Git Baseline Implementation Report

Date: 2026-07-12 (Asia/Shanghai)

Repository: `/Users/sunliang/Documents/Playground/MiniCode`

Task: `G0 Reproducible Repository Baseline`

Result: **COMPLETE_WITH_ACCEPTED_P0_LIMITATIONS**

Current P0 Gate: **GO_WITH_LIMITATIONS**

## 1. Scope and Safety Boundary

This baseline converts the accepted current filesystem snapshot into local,
reviewable Git history. It does not claim that the original `HEAD` contained the
project source. No push, force push, reset, checkout/restore overwrite, clean,
stash, rebase, amend, user-data deletion, Runtime behavior change, security
contract change, P1 work, MCP, RAG, multi-Agent, Skill execution, or model Provider
work was performed.

The older `P0_SECURITY_ACCEPTANCE_AUDIT.md` `NO_GO` decision remains in history as
the original finding. `P0_1_APPROVAL_BOUNDARY_REMEDIATION.md` records the repair,
and `P0_1_FINAL_ACCEPTANCE.md` is the controlling acceptance decision with Gate
`GO_WITH_LIMITATIONS`.

## 2. Recorded Initial Git State

The live state was recorded before any branch, staging, or commit operation:

- Working directory: `/Users/sunliang/Documents/Playground/MiniCode`
- Branch: `main`
- HEAD: `5149bcd30b8c1120535eafb52918bb2c316e0f95`
- Tracked paths: 2
- Untracked paths: 217, using `--untracked-files=all`
- Ignored paths: 216, using `--ignored --untracked-files=all`
- Tracked worktree modifications: 1
- Staged paths in the real index: 0
- Literal `git diff --check`: exit 0

Because the real index contained zero staged paths, the task did not trigger
`BLOCKED_BY_EXISTING_INDEX_STATE`.

## 3. Baseline Branch

Created local branch:

```text
baseline/p0-security-accepted
```

The branch was created from the recorded original HEAD. The pre-existing tracked
documentation modification and the predominantly untracked filesystem snapshot
were preserved. Nothing was pushed.

## 4. Explicit File Classification

The reviewed pre-report candidate snapshot contained 177 tracked or non-ignored
paths. There were no unclassified paths.

| Classification | Paths | Decision |
|---|---:|---|
| Project metadata | 6 | Include |
| Runtime source and README | 81 | Include |
| Tests and offline examples | 40 | Include |
| Project and development-history documentation | 45 | Include |
| P0/P0.1 security acceptance chain | 5 | Include |
| Unclassified | 0 | Block if nonzero |

`.env.example` was reviewed without printing values. Its nine assignments were
classified as eight non-secret configuration literals and one explicit placeholder;
none had a blocking credential shape, so it was included.

The following classes are excluded and ignored:

- real local environment files, including `.env` and `.env.local`;
- `.minicode/` Runtime databases, Trace, Artifact, and generated Skill state;
- `.playwright-cli/`, `output/`, browser logs, page state, and screenshots;
- `.DS_Store` files;
- Python bytecode and test/type/lint caches;
- virtual environments and generated `*.egg-info/` metadata;
- repository-local `build/`, `dist/`, wheel, and sdist outputs;
- coverage outputs and local database files.

A final tracked-path policy check found `BLOCKED_TRACKED_COUNT=0`.

## 5. Hygiene Changes

`.gitignore` was expanded with explicit sections for MiniCode Runtime state,
Python artifacts, local environment files, local databases, macOS metadata,
browser/runtime captures, coverage, and package build products.

Only allowed whitespace/EOF corrections were applied:

- `MINICODE_ARCHITECTURE_AUDIT.md`: removed trailing spaces on three header lines.
- `AGENTS.md`: removed a blank line at EOF.
- `docs/superpowers/plans/2026-07-12-dynamic-skill-rerouting.md`: removed a blank line at EOF.
- `docs/superpowers/plans/2026-07-12-list-files-no-progress.md`: removed a blank line at EOF.
- `docs/superpowers/plans/2026-07-12-p0-security-boundary.md`: removed a blank line at EOF.
- `docs/superpowers/specs/2026-07-12-claude-style-skill-packages-design.md`: removed a blank line at EOF.
- `docs/superpowers/specs/2026-07-12-dynamic-skill-rerouting-design.md`: removed a blank line at EOF.
- `docs/superpowers/specs/2026-07-12-list-files-no-progress-design.md`: removed a blank line at EOF.
- `minicode/skills/reroute.py`: removed a blank line at EOF.
- `tests/test_skill_rerouting.py`: removed a blank line at EOF.

No Runtime behavior or security contract was changed.

## 6. Secret-Safe Baseline Commits

Every slice used explicit paths or a generated, printed, and reviewed path list.
`git add .`, `git add -A`, and `git add --all` were never used. Before each commit,
the staged path list, `git diff --cached --check`, and a path/line/category/block-only
secret scan were reviewed.

| Commit | Subject | Changed paths |
|---|---|---:|
| `2ab8924` | `chore(repo): establish ignore rules and project metadata` | 6 |
| `54faa9c` | `feat(runtime): add MiniCode runtime and built-in tools` | 81 |
| `8f8cb15` | `test(runtime): add deterministic offline test suite and examples` | 40 |
| `f3d8924` | `docs(project): add architecture and project documentation` | 44 |
| `8c39c8e` | `security(p0): record implementation and accepted limitations` | 5 |

The evidence-bound baseline HEAD before adding this report was
`8c39c8e816f019d5eda7ac21621c7c63f0b2a480`.

## 7. Post-Baseline Verification

Verification was run after the five baseline content commits.

| Check | Result |
|---|---|
| Full offline suite | `367 passed in 13.47s`, exit 0 |
| `compileall` | `PYTHONPYCACHEPREFIX=<temporary> python3 -m compileall -q minicode`, exit 0 |
| Temporary-copy build | exit 0 |
| Temporary build artifacts | `minicode-0.1.0-py3-none-any.whl`, `minicode-0.1.0.tar.gz` |
| Repository `build/` / `dist/` | absent |
| `git diff --check` | exit 0 |
| `git diff --cached --check` | exit 0 |
| Worktree diff | empty before report creation |
| Index diff | empty before report creation |
| Blocked tracked paths | 0 |
| Full tracked secret scan | 7 known synthetic test/pattern fixtures, all `BLOCK=no`; no blocking finding |

The test command explicitly unset all supported MiniCode LLM configuration
variables, disabled bytecode writes, disabled the pytest cache provider, and used
no external model or network service.

## 8. Project Audit Snapshot

### Purpose and stack

MiniCode is a local, offline-first coding-Agent Runtime prototype for portfolio
and interview demonstration (`README.md:1-16`). Its declared stack is Python 3.11+,
Typer, Pydantic v2, SQLite, pytest, and setuptools/build (`pyproject.toml:1-32`).

### Implemented evidence

- Typer CLI entrypoint: `minicode/__main__.py:1-5`, `minicode/cli.py:1-422`.
- Runtime service wiring: `minicode/runtime/session.py:29-136`.
- Query Loop and Tool execution orchestration: `minicode/agent/loop.py`,
  `minicode/agent/tool_executor.py`.
- Broker-backed, call-bound execution Gateway: `minicode/execution/gateway.py:24-159`,
  `minicode/security/approval.py:94-252`.
- Deterministic offline regression suite: `tests/`, verified at 367 passing tests.

### Missing, partial, or risky areas

The accepted P0.1 limitations remain unchanged: macOS effective isolation is
`HARDENED_PROCESS`, not `STRICT`; network denial and read-only filesystem isolation
are unavailable; Permits are process-local unsigned bearer capabilities; Redactor
coverage is heuristic; the trusted in-process Python boundary is not hardened
against monkeypatching; and field-by-field boundary regression coverage is not
exhaustive (`P0_1_FINAL_ACCEPTANCE.md:244-252`, `319-370`).

### Portfolio highlights

The strongest reviewable evidence is the typed Runtime lifecycle, deterministic
offline ToolUse loop, strict ToolCall normalization, Broker-verified single-use
execution Permits, truthful capability reporting, pre-persistence redaction, and
the 367-test offline baseline.

## 9. Recommended Next Steps

Keep this branch local until a human reviews the six-commit baseline history,
especially the pre-existing interactive-streaming design modification included in
the documentation commit. Do not begin P1 or widen the executable surface as part
of baseline review. Any later merge, push, PR, stronger sandbox work, or additional
field-level security tests should be a separately authorized task.
