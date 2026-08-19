# D2 Boundary Invariants

This document freezes the behavior-preserving boundary contract for the limited
boundary refactor. The refactor may move orchestration code, but it must not
create a second owner for any authoritative runtime fact.

## Authority map

| Fact | Authoritative owner | Coordinator rule |
| --- | --- | --- |
| Run status and identity allocation | `minicode.agent.state.RunState` | Read or delegate; never mirror status or allocate replacement IDs. |
| Per-run aggregate state | `minicode.runtime.run_context.RunContext` | Mutate through its methods; never keep a parallel active Skill, step, or termination store. |
| Tool lifecycle | `minicode.runtime.tool_ledger.ToolCallLedger` | Use the injected ledger/lifecycle sink; never create a second ledger. |
| Termination decision | `minicode.agent.termination.TerminationPolicy` | Provide facts; never decide success independently. |
| Checkpoint encoding and persistence | `CheckpointCodec` and `CheckpointStore` | Request checkpoints through `CheckpointService`; never change schema or write a second checkpoint store. |
| Permission and approval | `PermissionBroker` and `ApprovalBroker` | Delegate review and grant issuance; never trust a coordinator boolean as authorization. |
| Execution authorization | `AuthorizedExecutionGateway` | Tool coordinators may call it through `ToolExecutor`; they must not bypass Permit verification. |
| Memory semantics | `MemoryExtractor` and `MemoryStore` | Preserve success-only write policy and existing semantic keys. |
| Artifact semantics | `ArtifactStore` | Preserve redaction, content hashes, and artifact references in `RunContext`. |

## Allowed dependency direction

```text
CLI / interactive
    -> Agent facade
    -> coordinators
    -> existing Runtime authorities
    -> existing infrastructure

Runtime execution evidence
    -> Eval (D2.3)
```

Runtime modules must not import Eval. Coordinators are orchestration adapters,
not domain or persistence owners. `ContextBuilder` remains a legacy
serialization/final-answer compatibility helper; the primary Context
authority remains `ContextResolver -> ContextBudgeter -> PromptBuilder`.

## Frozen gates

- D2.4 full offline suite: `938 passed, 14 skipped` (D2.3 archive baseline: `932 passed, 14 skipped`).
- Context Eval: `20/20`.
- Context semantic hash: `506513d52922284f9b6ee9aee0d22dcce49336850427ec67ece967f4128ba175`.
- Checkpoint schema, Recovery decisions, Grant/Permit/Gateway behavior, Memory semantics, Eval datasets, and CLI contracts remain unchanged.
