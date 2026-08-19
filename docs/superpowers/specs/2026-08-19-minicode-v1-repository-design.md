# MiniCode V1 Repository Design

**Date:** 2026-08-19

**Goal:** Turn the current MiniCode implementation into a clean, public V1
repository whose GitHub history starts with one initial release commit, while
preserving the existing local Git history and all unresolved user files.

## Confirmed Baseline

- Canonical local repository:
  `/Users/sunliang/Documents/Playground/MiniCode`
- Source branch: `feature/p1c3-memory-context-eval`
- Source commit: `edbd4d34924ddea9b4d2f0c12a2b35a0627c2dd7`
- Tracked worktree and index: clean before D0 work
- Tracked paths: 328
- Untracked paths: 94
- Untracked path-list SHA-256:
  `fcc68ead4db2b3679f707f8225f2ba554acd8377b1e2b8df4aac3b3f8858dbcb`
- Ignored paths: 1,260
- Git remote: none configured
- GitHub CLI account: `NuyoahUUU`, authentication currently invalid

The V1 source of runtime truth is the tracked tree at `edbd4d3`. Untracked files
are candidates, not implicit V1 source.

## Repository Strategy

The existing `.git` directory and all current branches remain intact locally.
The public release is assembled in an isolated worktree on an orphan branch so
that its first commit has no parent. Only this orphan release history is pushed
as GitHub `main`.

This produces two intentional views:

1. The local development repository retains Phase and remediation history for
   rollback and evidence.
2. The GitHub repository presents MiniCode V1 as a clean initial release with a
   single comprehensible project tree.

No reset, rebase, squash, force-update of an existing remote, or deletion of the
local `.git` directory is part of this design.

## V1 Content Boundary

### Included

- `minicode/`: the production Python package from `edbd4d3`
- `tests/`: the tracked deterministic offline suite from `edbd4d3`
- `evals/`: tracked, hash-locked Eval datasets, suites, policies, and baselines
- `examples/`: tracked runnable examples, excluding generated runtime state
- project entry points: `README.md`, `MINICODE.md`, `AGENTS.md`, `Makefile`,
  `pyproject.toml`, `.gitignore`, and `.env.example`
- current architecture, security, recovery, Eval, development, and usage docs
- small repository-governance documents needed to explain the V1 layout and
  generated-artifact policy
- maintained scripts only when their purpose, offline behavior, references, and
  current compatibility are verified

### Excluded From the Public V1 Tree

- Phase, audit, remediation, acceptance, and Git-baseline evidence whose value is
  historical rather than necessary to understand or operate V1
- `docs/superpowers/` implementation planning history
- generated caches, build output, local databases, runtime state, browser
  captures, virtual environments, and package metadata
- timestamped Eval run output and other ephemeral reports
- live-provider diagnostics, one-off monkey-patch scripts, and tutorial-style
  root tests that are not part of the maintained offline suite
- incomplete or unhashed Eval material, including the untracked
  `task-completion-v1` manifests that still contain placeholder digests
- job-search and resume material that is not part of the product contract
- any untracked path whose ownership, uniqueness, or reproducibility cannot be
  established safely

Excluded material is not deleted from the existing local repository. It remains
available on the existing branch or as an untouched untracked path.

## Target Layout

```text
MiniCode/
|-- minicode/              # production package
|-- tests/                 # maintained offline tests
|-- evals/                 # canonical deterministic Eval inputs
|-- docs/
|   |-- architecture/      # current architecture source of truth
|   |-- guides/            # setup, development, Eval, and usage guides
|   `-- decisions/         # only durable decisions needed by V1
|-- examples/              # runnable examples
|-- scripts/
|   |-- dev/               # verified maintenance utilities, if any
|   `-- eval/              # verified Eval automation, if any
|-- .env.example
|-- .gitignore
|-- AGENTS.md
|-- Makefile
|-- MINICODE.md
|-- README.md
`-- pyproject.toml
```

Directories are created only when they own included V1 content. Empty hierarchy
is not created for appearance.

## Documentation Policy

The public README is the primary entry point and must state:

- what MiniCode is and is not
- supported runtime capabilities and explicit limitations
- installation and offline quick start
- CLI, test, and deterministic Eval commands
- a short architecture map
- links to current documentation

Current documentation is organized by reader need, not by implementation Phase.
Historical Phase documents are preserved in local Git history but omitted from
the public V1 snapshot. Relative links and path references are updated after
relocation, and a link check covers all included Markdown files.

The README must not claim production-grade sandboxing, executable resume/replay,
live-provider quality, autonomous multi-agent behavior, or universal context
generalization.

## Generated Artifact Policy

The V1 `.gitignore` must cover:

- `.minicode/` runtime state
- Python bytecode, test/type/lint caches, coverage, virtual environments
- `build/`, `dist/`, wheels, source distributions, and `*.egg-info/`
- `.env` and `.env.*`, with `.env.example` explicitly allowed
- local SQLite databases
- browser captures and disposable `output/`
- ephemeral `reports/` output, unless a future canonical artifact is explicitly
  promoted through a narrow negation rule
- standard IDE and operating-system noise

Canonical Eval inputs under `evals/`, documentation, fixtures, and source files
must never be blanket-ignored.

## Behavior Freeze

Repository work may change paths, links, documentation, packaging metadata that
does not affect runtime semantics, and maintenance commands. It must not change:

- Agent Loop, RunState, RunContext, Tool ledger, Tool execution, approval,
  permit, gateway, safety, or recovery semantics
- checkpoint behavior
- context compression or budget semantics
- memory or artifact semantics
- Eval authority, tracked datasets, expectations, or provider behavior

The following final declarations must all remain `NO`:

```text
RUNTIME_BEHAVIOR_CHANGED
SAFETY_CONTRACT_CHANGED
RECOVERY_CONTRACT_CHANGED
CONTEXT_BEHAVIOR_CHANGED
MEMORY_CONTRACT_CHANGED
EVAL_AUTHORITY_CHANGED
DATASET_CHANGED
```

## Verification Gates

Before creating the V1 initial commit:

1. Review every included file and the complete release diff against `edbd4d3`.
2. Run `git diff --check` and confirm the release index contains only intended
   V1 files.
3. Verify `import minicode`, `python -m minicode --help`, the installed console
   entry point, and package metadata/build behavior.
4. Run focused Runtime, Context, Eval, and path-sensitive tests.
5. Run the full tracked offline suite and require no regression from the frozen
   `919 passed, 14 skipped` baseline.
6. Re-run deterministic Context Eval and require:
   `facts=8/8`, `constraints=6/6`, `stale=2/2`, `source_refs=4/4`, and semantic
   hash `506513d52922284f9b6ee9aee0d22dcce49336850427ec67ece967f4128ba175`.
7. Check included Markdown links and stale root-path references.
8. Scan included files for credential-shaped content without printing secret
   values.
9. Confirm the V1 release commit has zero parents and a clean tracked/index
   state.

Generated caches created by verification are ignored and are not added to the
release commit.

## Publication

After all gates pass, create one root commit with a release-oriented message such
as:

```text
Initial release: MiniCode v1
```

Publication requires the user to restore GitHub CLI authentication and provide
or approve the target repository name and visibility. The workflow may create a
new GitHub repository and push the orphan release branch as `main`; it must not
overwrite an existing remote repository without separate explicit approval.

## Completion Decision

`D0_REPOSITORY_HYGIENE = COMPLETE` requires a clean V1 tree, all verification
gates passing, unchanged runtime/context/eval behavior, no accidental inclusion
of user or generated files, and a zero-parent release commit ready for GitHub.

`READY_FOR_PACKAGE_ARCHITECTURE_AUDIT = YES` means only that repository ownership
and entry points are stable enough for a later evidence-based audit. It does not
authorize a package architecture rewrite in this work.
