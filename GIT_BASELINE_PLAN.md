# MiniCode Git Baseline Plan

Date: 2026-07-12 (Asia/Shanghai)

Repository: `/Users/sunliang/Documents/Playground/MiniCode`

Real index modified: **No**

## 1. Baseline State

- Branch: `main`
- HEAD: `5149bcd30b8c1120535eafb52918bb2c316e0f95`
- Only two paths are currently tracked:
  - `docs/superpowers/plans/2026-07-11-interactive-streaming-chat.md`
  - `docs/superpowers/specs/2026-07-11-interactive-streaming-chat-design.md`
- The second tracked file is modified in the worktree.
- Nearly all source, tests, docs, configuration, and examples are untracked.
- Literal `git diff --check` against the real index: exit 0.

This plan does not assume that every untracked file belongs in the first commit. Runtime data, browser artifacts, screenshots, generated files, and credential-shaped files are excluded or blocked pending review.

## 2. Recommended Version-Control Paths

Recommend including after review:

- Project metadata: `.gitignore`, `AGENTS.md`, `MINICODE.md`, `Makefile`, `README.md`, `pyproject.toml`.
- Product source: `minicode/**/*.py`, `minicode/prompts/base_system.md`.
- Tests: `tests/**/*.py`.
- Offline examples: `examples/buggy_project/**`, `examples/buggy_discount_project/**`, `examples/demo_task.txt`, excluding caches and `.DS_Store`.
- Maintained architecture/security/project docs under `docs/**`, excluding `.DS_Store`.
- Audit artifacts: `MINICODE_ARCHITECTURE_AUDIT.md`, `P0_SECURITY_BOUNDARY_IMPLEMENTATION.md`, `P0_SECURITY_ACCEPTANCE_AUDIT.md`, `GIT_BASELINE_PLAN.md`.

Conditional:

- `.env.example`: include only after a human confirms it contains placeholders only. This audit did not read its contents.
- `docs/superpowers/plans/**` and `docs/superpowers/specs/**`: include if the repository intentionally preserves development decision history; otherwise move them to a separate documentation-history commit or omit generated/ephemeral plans.
- Existing modified tracked file `docs/superpowers/specs/2026-07-11-interactive-streaming-chat-design.md`: review the pre-existing 14-addition/6-deletion change before including it.

## 3. Recommended Ignore Paths

Already ignored correctly:

- `.minicode/`
- `__pycache__/`
- `*.py[cod]`
- `.pytest_cache/`
- `.venv/`
- `.env` and `.env.*`, with `.env.example` exception
- `dist/`, `build/`, `*.egg-info/`

Add:

- `.DS_Store`
- `.playwright-cli/`
- `output/`
- optionally `*.log` if project logs are never fixtures

Recommended `.gitignore` patch (not applied):

```diff
 .minicode/
 __pycache__/
 *.py[cod]
 .pytest_cache/
 .venv/
 .env
 .env.*
 !.env.example
 dist/
 build/
 *.egg-info/
+.DS_Store
+.playwright-cli/
+output/
```

Do not use a broad `*.png` ignore: future maintained documentation images may be legitimate. Exclude the runtime `output/` root instead.

## 4. Sensitive and High-Risk Path Review

No file contents were read for this check. Only paths, categories, and version-control decisions are reported.

| Path | Category | Block from version control? |
|---|---|---:|
| `.env.local` | Live environment / credential-shaped configuration | **Yes**; already ignored. |
| `.env.example` | Credential template | **Conditional block** until placeholder-only human review. |
| `.minicode/` | Runtime DB, traces, artifacts, generated Skill state | **Yes**; already ignored. |
| `.playwright-cli/console-2026-07-06T01-41-05-493Z.log` | Browser automation log | **Yes**. |
| `.playwright-cli/console-2026-07-06T01-41-28-244Z.log` | Browser automation log | **Yes**. |
| `.playwright-cli/page-2026-07-06T01-41-05-976Z.yml` | Captured browser page state | **Yes**. |
| `output/playwright/*.png` (35 files) | Browser/account UI screenshots; possible personal data | **Yes**. |
| `.DS_Store`, `docs/.DS_Store`, `docs/superpowers/.DS_Store`, `examples/.DS_Store` | Finder metadata | **Yes**; non-source noise. |
| `minicode.egg-info/` | Generated packaging metadata | **Yes**; already ignored. |
| `**/__pycache__/`, `*.pyc`, `.pytest_cache/` | Generated test/runtime cache | **Yes**; already ignored. |

The `output/playwright` filenames refer to Boss Zhipin/browser interaction captures. Their 63 MB total size and account-UI context make them inappropriate for the source baseline even if no credential is visible.

## 5. Temporary Index Simulation

The real index was not modified. No `git add` command was executed.

Method:

1. Create a temporary index and run `GIT_INDEX_FILE=<tmp>/index git read-tree HEAD`.
2. Build a 170-path recommended list excluding `.env.example`, runtime/browser output, caches, generated metadata, and `.DS_Store`.
3. Hash current files into a temporary Git object directory under `/tmp` and point the temporary index at those blobs with `git update-index --cacheinfo`.
4. Use the real object directory as a read-only alternate for HEAD.
5. Delete the temporary index/object directory.
6. Verify real Git loose-object count stayed `2296 -> 2296`.

Result:

- Recommended path count: 170.
- Simulated name-status: 168 `A`, 1 `M`, 1 tracked unchanged plan file.
- Simulated stat: `169 files changed, 29703 insertions(+), 6 deletions(-)`.
- Simulated `git diff --cached --check`: exit 2.
- Real `git diff --check`: exit 0.

### Simulated name-status

```text
A  .gitignore
A  AGENTS.md
A  MINICODE.md
A  MINICODE_ARCHITECTURE_AUDIT.md
A  Makefile
A  P0_SECURITY_BOUNDARY_IMPLEMENTATION.md
A  README.md
A  docs/audit/**
A  docs/claude_code_architecture_notes.md
A  docs/design.md
A  docs/interview/**
A  docs/project_structure.md
A  docs/resume.md
A  docs/security_execution_boundary.md
A  docs/superpowers/plans/** (except the already tracked unchanged interactive streaming plan)
A  docs/superpowers/specs/** (untracked files)
M  docs/superpowers/specs/2026-07-11-interactive-streaming-chat-design.md
A  examples/** (excluding .DS_Store and caches)
A  minicode/** (source/package data only)
A  pyproject.toml
A  tests/** (Python source only)
```

The grouped representation above corresponds to the exact 169 changed paths from the simulation; the full path set is the intersection of those roots with the exclusions stated in this report. The two newly generated acceptance reports were not present during this first simulation and should be added to the audit/report commit after review.

### Simulated diff-check findings

Existing files that must be cleaned or consciously accepted before a broad baseline commit:

- `AGENTS.md:26`: blank line at EOF.
- `MINICODE_ARCHITECTURE_AUDIT.md:3-5`: trailing whitespace.
- `docs/superpowers/plans/2026-07-12-dynamic-skill-rerouting.md:87`: blank line at EOF.
- `docs/superpowers/plans/2026-07-12-list-files-no-progress.md:237`: blank line at EOF.
- `docs/superpowers/plans/2026-07-12-p0-security-boundary.md:114`: blank line at EOF.
- `docs/superpowers/specs/2026-07-12-claude-style-skill-packages-design.md:82`: blank line at EOF.
- `docs/superpowers/specs/2026-07-12-dynamic-skill-rerouting-design.md:83`: blank line at EOF.
- `docs/superpowers/specs/2026-07-12-list-files-no-progress-design.md:97`: blank line at EOF.
- `minicode/skills/reroute.py:42`: blank line at EOF.
- `tests/test_skill_rerouting.py:44`: blank line at EOF.

These files were not modified during this audit.

## 6. Recommended Baseline Commit Order

Keep commits reviewable and avoid one 29k-line initial blob:

1. `chore(repo): establish ignore rules and project metadata`
   - `.gitignore`, `AGENTS.md`, `MINICODE.md`, `Makefile`, `pyproject.toml`.
   - Include `.env.example` only after placeholder review.
2. `feat(runtime): add MiniCode runtime and built-in tools`
   - `minicode/**`, `README.md`.
3. `test(runtime): add deterministic offline test suite and examples`
   - `tests/**`, `examples/**`.
4. `docs(project): add architecture, security, interview, and audit documentation`
   - Maintained `docs/**`, `MINICODE_ARCHITECTURE_AUDIT.md`.
   - Review whether Superpowers plans/specs belong here or in a separate history commit.
5. `security(p0): document implementation and acceptance status`
   - `P0_SECURITY_BOUNDARY_IMPLEMENTATION.md`.
   - `P0_SECURITY_ACCEPTANCE_AUDIT.md`.
   - `GIT_BASELINE_PLAN.md`.

Do not baseline `output/`, `.playwright-cli/`, `.minicode/`, `.env.local`, caches, or generated package metadata.

## 7. Required Pre-Commit Review

Before any real staging:

1. Apply the recommended ignore patch.
2. Review `.env.example` manually for placeholder-only content without displaying values in shared logs.
3. Review or discard the pre-existing tracked design-file modification.
4. Resolve the simulated diff-check findings.
5. Decide whether development plans/specs are durable project documentation.
6. Re-run the full offline suite and P0 acceptance after fixing P0-001.

## 8. Commands for the User to Run Later

These are review commands, not commands executed by this audit:

```bash
cd /Users/sunliang/Documents/Playground/MiniCode

git status --short --ignored
git diff -- docs/superpowers/specs/2026-07-11-interactive-streaming-chat-design.md
git diff --check

find . -name .DS_Store -o -path './output/*' -o -path './.playwright-cli/*'
git check-ignore -v .env.local .minicode minicode.egg-info

env -u MINICODE_LLM_ENABLED \
    -u MINICODE_LLM_PROVIDER \
    -u MINICODE_LLM_API_KEY \
    -u MINICODE_LLM_BASE_URL \
    -u MINICODE_LLM_MODEL \
    -u MINICODE_LLM_FALLBACK \
    PYTHONDONTWRITEBYTECODE=1 \
    python3 -m pytest -q -o addopts='' -p no:cacheprovider
```

After reviewing each commit slice, stage only explicit paths. Never use `git add .` or `git add -A` for this baseline.
