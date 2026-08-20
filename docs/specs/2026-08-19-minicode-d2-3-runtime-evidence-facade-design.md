# MiniCode D2.3 Runtime Evidence Facade

## Status

Design approved for implementation planning after review.

## Goal

Move post-run evidence collection behind a Runtime-owned reader so Eval can
drive `RuntimeSession` / `Agent` while consuming a stable projection of
authoritative Runtime facts instead of reconstructing those facts from Agent
internals, SQLite tables, trace files, and checkpoint storage.

## Ownership Decision

The implementation lives in `minicode/runtime/evidence.py` because the
snapshot describes what Runtime authoritatively observed. Runtime owns the
reader and DTO. Eval consumes the DTO and remains responsible for expectations,
verdicts, metrics, and failure classifications.

```text
RunState / RunContext / ToolCallLedger / Checkpoint / Artifact / Trace
                              |
                              v
                    RuntimeEvidenceReader
                              |
                              v
                 ExecutionEvidenceSnapshot
                              |
                              v
                             Eval
```

`RuntimeEvidenceReader` is a reader/projector. It owns no mutable runtime
state, does not implement a second state machine, and does not import
`minicode.eval`.

## Snapshot Contract

`ExecutionEvidenceSnapshot` is an immutable (`frozen`) DTO containing facts
only. It may include:

- run identity, terminal status, terminal reason, and final output;
- ordered step/turn facts;
- ordered tool-call facts from `ToolCallLedger`, including call identity,
  tool name, lifecycle status, side-effect class, result status, and recovery
  retry classification;
- artifact references and stable artifact metadata/provenance;
- checkpoint facts and existing checkpoint-chain verification output;
- recovery-relevant observations;
- stable trace projection facts when required by the existing Eval contract.

It must not include Eval judgments or expected values, including `task_success`,
scores, expected-tool flags, metric values, or Eval failure codes.

## Reader Dependencies

The reader accepts narrow Runtime-owned evidence sources rather than an
unrestricted `SQLiteStore`:

- authoritative `RunState` / `RunContext` observation;
- `ToolCallLedger` observation;
- existing checkpoint reader/service and chain verification result;
- D2.2 persistence capability views for artifact/trace facts where needed;
- existing trace projection/evidence reader where a stable trace fact is part
  of the current contract.

The reader must prefer `ToolCallLedger` for tool lifecycle truth and existing
RunState / RunContext authorities for run and terminal truth. Trace remains
projection/evidence, never Runtime authority. The reader must not query SQLite
tables directly or regain a wide compatibility-store dependency.

## Eval Integration Boundary

Eval may continue to construct and drive `RuntimeSession` / `Agent`. After the
task finishes, adapters call one Runtime evidence entry point and pass the
result downstream:

```text
Eval adapter -> Agent.run(...)
             -> RuntimeEvidenceReader.snapshot(...)
             -> ExecutionEvidenceSnapshot
             -> existing Eval evidence/metric projection
```

The first implementation slice targets the direct post-run reads currently in
`minicode/eval/adapters.py`, especially `agent.store.db_path`, trace JSONL
decoding, checkpoint-store reads, and direct Agent/RunContext field assembly.
Context and Memory adapters are migrated only where they perform the same
post-run reconstruction. Eval dataset schemas, evaluator semantics, report
contracts, and semantic hashes must remain unchanged.

## Error and Completeness Rules

- Snapshot creation is read-only and must not mutate Runtime state or
  persistence.
- Missing or invalid authoritative evidence remains explicit in the existing
  typed verification/error contracts; the reader must not fabricate success or
  terminal facts.
- Reader output preserves ordering and identity from its sources.
- Existing fail-closed behavior for checkpoint, artifact, trace, and recovery
  evidence is retained.

## Architecture Invariants

1. `RuntimeEvidenceReader` owns no Runtime state.
2. `ExecutionEvidenceSnapshot` is immutable.
3. Snapshot contains facts, not Eval judgments.
4. Eval may drive Runtime but does not reconstruct Runtime truth.
5. Tool lifecycle authority remains `ToolCallLedger`.
6. Run authority remains `RunState` / `RunContext`.
7. Checkpoint authority remains the existing checkpoint subsystem.
8. Trace remains projection/evidence, not authority.
9. Reader does not depend on unrestricted `SQLiteStore`.
10. Runtime never imports `minicode.eval`.

## Non-Goals

- No Runtime state-machine redesign.
- No RunContext refactor or `tool_calls: Any` cleanup.
- No D2.2 physical SQLite split or schema change.
- No new Eval Evidence authority or evaluator redesign.
- No Dataset, report, metric, or gate semantic changes.
- No automatic Artifact rehydration or live-provider behavior changes.

## Verification Gates

- D2.3 architecture invariant tests pass.
- Existing Eval adapter, execution, evidence, recovery, trace, checkpoint,
  and runtime tests pass.
- Full offline regression remains behavior-equivalent; only new invariant tests
  may increase the pass count.
- Context Eval remains `20/20` with semantic hash
  `506513d52922284f9b6ee9aee0d22dcce49336850427ec67ece967f4128ba175`.
- Import smoke has zero failures.
- Wheel and sdist build successfully.
- `git diff --check` passes and the slice is committed independently.
