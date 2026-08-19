# D2.2 Persistence Ownership

## Capability Map

`SQLiteStore` remains the compatibility facade and the single SQLite schema/
connection implementation. Its public methods map to these ownership domains:

| Capability | Methods | Table | Owner |
| --- | --- | --- | --- |
| Memory | `observe_existing`, `forget`, `list_records`, `delete`, `insert_record` (internal SQLite implementation) | `memories` | `MemoryStore` |
| Artifact | `create_artifact`, `list_artifacts`, `get_artifact` | `artifacts` | `ArtifactStore` |
| Trace / runs | `start_run`, `finish_run` | `trace_runs` | Runtime lifecycle |
| Skill metadata | `sync_skill_metadata` | `skill_metadata` | Runtime composition root |
| Security audit | `create_permission_event`, `list_permission_events`, `create_approval_event` | `permission_events`, `approval_events` | Permission/approval audit |
| Shared infrastructure | SQLite path, schema initialization, connection and transaction lifecycle | all tables | `SQLiteStore` |

## Consumer Matrix

| Consumer | Narrow dependency | Excluded capability |
| --- | --- | --- |
| `MemoryStore` | `MemoryPersistence` | artifacts, trace, skills, security audit |
| `ArtifactStore` | `ArtifactPersistence` | memories, trace, skills, security audit |
| `RunLifecycleCoordinator` / `Agent` | `TracePersistence` | memories, artifacts, skills, security audit |
| Runtime skill wiring | `SkillMetadataPersistence` | memories, artifacts, trace, security audit |
| `PermissionBroker` / `ToolExecutor` | `SecurityAuditPersistence` | memory, artifact, skill metadata, authorization decisions |

The views in `minicode.persistence` are deliberately thin. They do not expose
the wrapped store, raw SQLite connections, or authorization decisions. Existing
`SQLiteStore(...)` construction remains supported and is converted to the
appropriate view at the composition boundary.

## Invariants

- No schema, table, column, migration, or database path changes.
- SQLite transaction boundaries remain in the compatibility implementation.
- Memory promotion, artifact hashing, trace projection, skill routing, and
  permission/approval authority remain in their existing domain subsystems.
- `Grant`, `Permit`, `Gateway`, Runtime state, D2.1 coordinators, and Eval
  authority are outside this slice.
