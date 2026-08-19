# D2 Limited Boundary Refactor Closure Audit

Audit baseline: D2.4 working tree after D2.3 commit
`9c8101e51422993030bb9aae2d4ac6edd2684b25`.

## Boundary Closure Matrix

| Boundary | Before D2 | Current | Authority clear? | Remaining debt | Blocker? |
| --- | --- | --- | --- | --- | --- |
| Agent orchestration | Agent loop held orchestration details | Agent facade delegates lifecycle/context/tool coordination | Yes | Agent remains a large facade | No |
| Run authority | Run state/context facts spread across loop | `RunState` + `RunContext` remain authoritative | Yes | `RunContext.tool_calls` weak annotation | No |
| Tool lifecycle | Direct loop/ledger coupling | `ToolCallLedger` remains lifecycle authority | Yes | None in D2 scope | No |
| Safety | Grant/Permit/Gateway mixed with execution wiring | Existing brokers/gateway unchanged | Yes | None in D2 scope | No |
| Recovery | Recovery inspected persistence/checkpoints directly | Existing Recovery service remains authority | Yes | Trace/checkpoint structural cluster | No |
| Persistence | Wide `SQLiteStore` access | Narrow persistence capabilities for production consumers | Yes | Wide SQLite compatibility facade | No |
| Context | Legacy builder could be mistaken for owner | Resolver -> Budgeter -> PromptBuilder is primary; builder is compatibility-only | Yes | Eventual legacy builder removal | No |
| Memory / Artifact | Store and artifact wiring coupled | Existing Memory/Artifact owners and capabilities preserved | Yes | SQLite backend remains shared | No |
| Trace | Trace could be read as runtime truth | Trace remains projection/evidence | Yes | Concrete projection/checkpoint imports | No |
| Checkpoint | Checkpoint data coupled to trace projection | Existing checkpoint codec/store/service remain authority | Yes | Structural cycle cluster | No |
| Runtime -> Eval evidence | Eval reconstructed post-run facts | `RuntimeEvidenceReader` -> immutable snapshot | Yes | None in scoped path | No |
| Public API | Exports were mostly implicit | V1 imports documented and tested | Yes | Internal direct-module imports remain | No |
| Import dependencies | Top-level imports worked with residual clusters | 117-module smoke, 0 failures; no new top-level cycle | Yes | 4 residual concrete clusters | No |

## Behavior Freeze

```text
RUNTIME_AUTHORITY_CHANGED = NO
SAFETY_AUTHORITY_CHANGED = NO
RECOVERY_CONTRACT_CHANGED = NO
CHECKPOINT_SEMANTICS_CHANGED = NO
TRACE_SEMANTICS_CHANGED = NO
CONTEXT_BEHAVIOR_CHANGED = NO
MEMORY_BEHAVIOR_CHANGED = NO
PERSISTENCE_SEMANTICS_CHANGED = NO
EVAL_AUTHORITY_CHANGED = NO
DATASET_CHANGED = NO
REPORT_SEMANTICS_CHANGED = NO
METRIC_SEMANTICS_CHANGED = NO
GATE_SEMANTICS_CHANGED = NO
PUBLIC_API_BREAKING_CHANGE = NO
TYPING_DEBT_DEFERRED = YES
```

## Verification Evidence

```text
D2.2 collection: 937 collected, 923 passed, 14 skipped
D2.3 collection: 946 collected, 932 passed, 14 skipped
D2.4 collection: 952 collected, 938 passed, 14 skipped
Context Eval: 20/20
Context semantic hash: 506513d52922284f9b6ee9aee0d22dcce49336850427ec67ece967f4128ba175
Import smoke: 117 modules, 0 failures
Wheel: PASS
sdist: PASS
git diff --check: PASS
```

## Deferred Debt

- `ContextBuilder` remains for legacy text serialization and final-answer compatibility.
- `SQLiteStore` remains a wide compatibility facade over the shared SQLite backend.
- `RunContext.tool_calls: Any` remains deferred because narrowing it would alter a broad runtime contract.
- Trace/checkpoint concrete import clusters remain structural debt, with no top-level import blocker.
- `compressor.py` complexity and package-wide directory movement remain out of scope.

## Stop Decision

The remaining debt is not a correctness, authority, compatibility, or evidence
blocker. The current structure supports the next Demo, Coding Task Benchmark,
and Live Provider Eval work without another package-wide architecture rewrite.

```text
D2_ARCHITECTURE_STOP_DECISION = FREEZE
```
