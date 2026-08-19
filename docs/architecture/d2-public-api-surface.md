# D2 Public API Surface

The V1 public surface remains intentionally small. D2 cleanup documents roles
without removing compatibility imports.

| Symbol / surface | Current export | Actual role | Keep public? | Compatibility risk |
| --- | --- | --- | --- | --- |
| `minicode.agent.Agent` | `minicode.agent` lazy export | Public runtime facade | Yes | High |
| `minicode.runtime.RuntimeSession` | `minicode.runtime` lazy export | Runtime composition root | Yes | High |
| `minicode.context.ContextBuilder` | `minicode.context` export | Legacy text compatibility serializer | Yes | Medium; existing tests/imports |
| `minicode.context.ContextCompressor` | `minicode.context` export | Context/artifact compression service | Yes | Medium |
| `minicode.runtime.evidence.ExecutionEvidenceSnapshot` | Stable module import | Immutable Runtime facts projection | Yes | Medium; D2.3 Eval boundary |
| `minicode.runtime.evidence.RuntimeEvidenceReader` | Stable module import | Runtime-owned read-only projector | Yes | Medium; D2.3 Eval boundary |
| `MemoryPersistence`, `ArtifactPersistence`, `TracePersistence`, security/skill protocols | `minicode.persistence` module | Narrow capability contracts | Internal capability API | Low; production consumers use narrow views |
| `SQLite*Persistence` views | `minicode.persistence` module | Shared SQLite compatibility implementations | Internal | Low; do not expose as subsystem authority |
| `RunLifecycleCoordinator`, `ContextSkillCoordinator`, `ToolStepCoordinator` | Direct module import only | Agent orchestration helpers | No new public commitment | Medium; retain imports for compatibility |
| Trace/checkpoint projection helpers | Direct module imports | Internal evidence/projection helpers | No new public commitment | Low; authority remains unchanged |

`PUBLIC_API_BREAKING_CHANGE = NO`. README, examples, and existing tests retain
their documented imports. D2 does not remove or rename a public V1 symbol.
