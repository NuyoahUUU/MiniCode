# Progressive Skill Discovery Design

Status: approved by the user on 2026-07-11.

## Goal

Move MiniCode from lexical-first routing to a model-first, progressively disclosed
Skill discovery path while preserving deterministic offline fallback and every
existing Runtime security gate.

## Chosen design

The Runtime performs a private, non-streaming control-plane request before the
normal Query Loop. That request contains only the user task and a compact Skill
catalog with `name`, `scenario`, and `permission`. `scenario` is derived from the
existing `intent` field so existing workspace Skill files remain compatible.

The selector has three distinct outcomes:

1. a registered Skill name: load that Skill's complete definition into the
   execution context;
2. explicit no match: enter normal Kimi conversation with no callable Tools and
   do not invoke the lexical router;
3. selection unavailable: use the existing lexical recall and rerank path.

Unknown names and malformed model output fail closed to no Skill. They never
become Runtime ToolCalls and never grant Tool authority.

After selection, the compact catalog remains available as capability metadata,
and only the active Skill is expanded with its description, intent, tags, tools,
permission, boundary, and examples. Callable Tools remain:

```text
active Skill tools
intersection registered Tools
intersection current Collaboration stage
```

Every concrete ToolCall still passes strict schema normalization,
`PermissionBroker`, `RiskClassifier`, `SecurityPolicy`, and the Registry's
defense-in-depth review.

## Alternatives considered

- Keep lexical-first routing: deterministic, but Kimi never performs semantic
  selection and all Skill metadata remains unnecessarily exposed.
- Implement `select_skill` as a Runtime Tool: closer to a visible ToolSearch
  metaphor, but it creates a circular authorization problem and can reintroduce
  streamed text/tool-call mixing.
- Chosen private selector request: one extra Kimi request, but a small interface,
  no public stream, clear three-state fallback semantics, and no security bypass.

## Data flow

```text
task
-> compact Skill catalog
-> Kimi non-streaming selection
   -> registered name: expand one Skill
   -> explicit none: normal conversation, tools=[]
   -> unavailable: lexical router fallback
-> Memory and Collaboration planning only for the selected Skill
-> Query Loop
-> Agentic Search through list_files/read_file/grep_code
-> existing permission and verification gates
-> Trace; successful selected-Skill runs may write Memory
```

## Boundaries

- No Embedding, vector database, or RAG is introduced.
- The flat JSON/YAML Skill Registry remains the source of truth.
- The deterministic `SkillRouter` remains available for offline execution and
  the `minicode skills route` diagnostic command.
- No-match conversations do not retrieve or write procedural Memory.
- Failed and cancelled runs write Trace only.
- The pytest patch recipe is unchanged.

## Verification

Tests must prove compact catalog shape, Kimi known/none/invalid parsing, lexical
fallback only for unavailable selection, active-Skill-only expansion, no-match
conversation, Tool ceiling preservation, trace source metadata, and unchanged
pytest repair behavior. Final verification is `python -m pytest -q`.
