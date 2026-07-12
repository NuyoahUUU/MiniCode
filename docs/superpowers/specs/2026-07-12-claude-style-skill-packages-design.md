# Claude-Style Skill Packages Design

## Goal

Replace generated single-file built-in Skills with Claude-style filesystem
packages while retaining legacy JSON/YAML compatibility and MiniCode's stricter
security boundary.

## Package anatomy

```text
skill-name/
├── SKILL.md          # required: YAML frontmatter + concise instructions
├── scripts/          # optional deterministic helpers
├── references/       # optional knowledge loaded on demand
└── assets/           # optional output resources, not prompt context
```

These are four package components and three disclosure levels: frontmatter
metadata, activated SKILL.md body, and on-demand bundled resources. There is no
separate `skill.yaml`.

## Supported frontmatter

MiniCode requires `name` and `description`, supports Claude-style
`allowed-tools`, `disable-model-invocation`, and `user-invocable`, and retains
the MiniCode extensions `permission`, `boundary`, `tags`, and `examples` for
deterministic offline routing and audit. `allowed-tools` is an authorization
ceiling only; it never pre-approves a Tool or bypasses ToolExecutor.

## Loading pipeline

`SkillRegistry.list_metadata()` reads only SKILL.md frontmatter and legacy flat
metadata. ProgressiveSkillDiscovery builds the compact catalog and performs
model/lexical selection from that snapshot. Only after a registered name is
selected does `SkillRegistry.load_definition(name)` read the Markdown body and
inventory its `scripts/`, `references/`, and `assets/`. Explicit no-match and an
empty catalog read no Skill body. Dynamic rerouting loads only the newly selected
body.

References and assets are not bulk-loaded. The activated body and a relative
resource inventory tell the executor what exists. References may be read through
the existing reviewed `read_file` Tool when the active Skill allows it. Scripts
may only run through reviewed Runtime tools; package presence grants no execute
permission. Assets remain paths for reviewed output workflows and are not added
to the prompt automatically.

## Validation and limits

- Package directory, SKILL.md, and every bundled resource must be regular,
  non-symlink paths inside the workspace Skill root.
- SKILL.md is limited to 50,000 UTF-8 bytes and 500 lines.
- Resource inventory is limited to 200 files and relative paths.
- Missing/malformed frontmatter, duplicate names, invalid names, missing
  SKILL.md, and unsupported top-level package files fail closed.
- Skill content has `SKILL_POLICY` authority but cannot override Base System,
  Runtime Security, PermissionBroker, or SecurityPolicy.

## Built-in migration

Bundled content is defined as deterministic package files. The existing
`.minicode/builtin-skills-lock.json` continues to identify generated content.
If a flat built-in JSON still matches its lock hash, initialization replaces it
with a validated package and records the package hash. A modified flat file is
preserved as a legacy override and no same-name package is generated. Existing
managed packages refresh only when their aggregate package hash matches the
lock. User-modified packages are preserved.

## Compatibility

Legacy `.json/.yaml/.yml` Skills continue to load. Their current fields become
metadata, their instructions remain empty, and existing Context formatting is
preserved. `list_skills()` remains a compatibility API returning full
definitions; ProgressiveSkillDiscovery switches to the lazy metadata API.

## Verification

Tests cover metadata-only discovery, one-body activation, no-match zero-body
loads, reroute one additional body, package resources, symlink/size failures,
legacy compatibility, safe generated migration, Context injection, unchanged
Tool authorization, security authority, pytest repair E2E, and the full suite.
