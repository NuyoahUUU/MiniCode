# MiniCode Adaptive Memory Design

Date: 2026-08-20
Status: Approved for implementation planning

## Problem

MiniCode already has memory models, SQLite persistence, lifecycle states,
retrieval, extraction, and CLI management. However, those capabilities are
currently attached to successful, Skill-routed `Agent.run()` executions. The
lightweight conversation path intentionally bypasses `Agent.run()` to avoid
tools, run records, checkpoints, and traces, so it also bypasses memory read
and write behavior.

As a result:

- lightweight conversation cannot recall stored user facts or preferences;
- explicit remember and forget requests do not reach `MemoryExtractor`;
- the model cannot accurately disclose its stored user or workflow memories;
- most current records are procedural workflow memories;
- retrieval scoring is primarily lexical and does not represent importance,
  freshness, or demonstrated usefulness.

## Goals

1. Let lightweight conversation recall relevant active user memories without
   creating an Agent run or trace.
2. Learn stable user facts, preferences, project decisions, and long-lived
   constraints from conversation without storing raw chat transcripts.
3. Make explicit remember, correct, and forget requests deterministic and
   immediately governed by the memory lifecycle.
4. Allow the user and model to inspect real stored personal and procedural
   memories.
5. Score memory confidence, importance, and query relevance separately.
6. Preserve the existing security, redaction, lifecycle, scope, and conflict
   rules.

## Non-Goals

- Fine-tuning or changing model weights.
- Persisting every chat message.
- Treating model-inferred memories as certain facts.
- Adding traces, run rows, checkpoints, or tool execution to ordinary chat.
- Replacing project instructions or Skills with learned memory.
- Building vector search in the first implementation.

## Chosen Approach

Use a hybrid memory pipeline:

1. Local rules identify explicit remember, forget, correction, and memory
   inspection requests.
2. The configured LLM performs structured extraction and scoring for implicit
   memories after a successful lightweight conversation response.
3. SQLite remains the source of truth for lifecycle, scope, conflict handling,
   redaction, promotion, and deletion.
4. Retrieval uses a deterministic composite score built from lexical
   relevance, confidence, importance, recency, scope, and usage evidence.

This preserves predictable governance while allowing semantic extraction that
cannot be completed with hard-coded phrases alone.

## Memory Categories

The existing categories remain authoritative:

- `USER_FACT`: stable information about the user.
- `USER_PREFERENCE`: stable response or working preferences.
- `PROJECT_DECISION`: decisions that apply to the current project.
- `LONG_LIVED_CONSTRAINT`: durable project or user constraints.
- `PROCEDURAL`: successful project workflows learned from audited runs.

Transient state, tool traces, ephemeral results, secrets, credentials, and raw
conversation messages are never promoted into active long-term memory.

## Data Model

Keep the existing `confidence`, `observation_count`, `status`, `scope`,
`expiration_policy`, and provenance fields. Add:

| Field | Type | Purpose |
| --- | --- | --- |
| `importance` | float, 0..1 | Durable value independent of the current query. |
| `last_confirmed_at` | timestamp, nullable | Last explicit or repeated confirmation. |
| `last_used_at` | timestamp, nullable | Last successful retrieval into model context. |
| `use_count` | integer | Number of successful context injections. |
| `source_kind` | enum-like text | `agent_run`, `conversation_explicit`, or `conversation_inferred`. |

Schema changes are additive SQLite migrations with safe defaults for existing
rows. Existing memories remain readable and receive neutral importance and
usage defaults.

`relevance` and the final retrieval score are query-specific and are not stored
as permanent properties of a memory.

## Scoring Model

### Confidence

Confidence answers: "How likely is this memory accurate?"

- Explicit `remember` requests start at `1.0` and become active immediately.
- Explicit corrections start at `1.0` and supersede conflicting active rows.
- Implicit model extractions start below the active threshold.
- Repeated matching observations raise confidence and observation count.
- Contradictions do not average together; they create a conflict that requires
  an explicit correction or sufficient new evidence before replacement.

### Importance

Importance answers: "Is this worth retaining?"

- Identity facts, stable preferences, durable constraints, and project
  decisions score high.
- Situational preferences and weak inferences score lower.
- Temporary state is rejected regardless of model-assigned importance.
- Explicit user memories receive an importance floor but remain subject to
  secret and ephemeral-data rejection.

### Relevance And Retrieval

Relevance answers: "Does this memory help answer the current request?"

The first implementation uses deterministic normalized components:

```text
retrieval_score =
    relevance * 0.50
  + confidence * 0.25
  + importance * 0.15
  + freshness * 0.10
  + bounded scope and successful-use boosts
```

Rules:

- Relevance combines normalized title, content, tag, semantic-key, and memory
  type matches.
- Current-project scope outranks global scope for project tasks; unrelated
  project scopes are excluded.
- Explicit memories do not expire automatically solely because they are old.
- Inferred memories can decay when unconfirmed and unused.
- A low-confidence memory cannot win only because it is recent.
- Only the top bounded set is injected, and each injected item retains its
  type, scope, confidence, and provenance metadata.

Weights are named constants so they can be evaluated and tuned without schema
changes.

## Conversation Data Flow

### Ordinary Conversation

1. Classify the input as conversation or workspace task.
2. Query active global `USER_FACT` and `USER_PREFERENCE` records relevant to
   the input.
3. Add the bounded memory context to the lightweight no-tool model request.
4. Return the answer without Agent run, trace, checkpoint, or run-row writes.
5. Ask the model for structured implicit memory candidates.
6. Validate, redact, score, and observe accepted candidates in SQLite.
7. Keep candidates inactive until lifecycle promotion rules are satisfied.

If extraction fails, the answer remains successful and no memory is written.
Memory learning is auxiliary and must not break conversation.

### Explicit Remember

1. Detect the directive before general intent routing.
2. Extract one or more structured facts.
3. Apply secret, credential, and ephemeral-data rejection.
4. Persist accepted facts as approved active memories.
5. Respond with exactly what was remembered, including scope.
6. Do not create an Agent trace or run row.

### Correction And Forget

Corrections supersede the conflicting semantic key and retain the old row as
inactive history. Forget requests create or update a tombstone so the same
inferred fact cannot immediately resurrect. A direct delete remains available
for permanent record removal through memory management commands.

### Memory Inspection

Questions such as "What do you remember about me?" and "What workflow memories
do you have?" are handled as memory inspection, not ordinary open conversation.
The response is generated only from MemoryStore results and clearly separates:

- user facts and preferences;
- project decisions and constraints;
- procedural workflow memories;
- inactive candidates, only when explicitly requested.

If no matching active records exist, MiniCode states that accurately.

## Interactive Management

Add interactive commands backed by the same MemoryStore used by the existing
top-level CLI:

```text
/memory
/memory list [personal|project|workflow|all]
/memory search <query>
/memory forget <memory-id-or-query>
/memory delete <memory-id>
```

`/memory` defaults to a concise categorized list. Ambiguous query-based forget
requests show matching records and require a specific selection; they never
delete multiple records silently. Help text documents the commands.

The existing commands remain supported:

```text
minicode memory list --workspace .
minicode memory search QUERY --workspace .
minicode memory delete MEMORY_ID --workspace .
```

## Trace And Persistence Boundary

Ordinary conversation, memory inspection, and explicit memory management do
not create Agent traces, trace-run records, checkpoints, tool calls, or
procedural workflow memories.

They may create narrowly scoped memory rows and memory lifecycle audit events
inside `minicode.db`. These records contain structured sanitized memory data,
not raw prompts or model responses. Audited workspace tasks keep their existing
trace and procedural-memory behavior.

## Security And Failure Handling

- Run redaction and secret detection before any persistence.
- Reject API keys, tokens, passwords, credentials, private keys, cookies, and
  high-risk secret patterns even when the user says to remember them.
- Validate LLM extraction against a strict schema and bounded item count.
- Treat malformed extraction, timeout, provider failure, or invalid scores as
  "no candidates" rather than failing the conversation.
- Fail closed to the audited Agent path when intent classification fails, as it
  does today.
- Do not inject inactive, forgotten, rejected, expired, superseded, or
  unrelated-project records.
- Do not let learned memory override current user instructions, project rules,
  security policy, or Skill constraints.

## Testing Strategy

### Unit Tests

- Structured extraction accepts stable facts and rejects ephemeral or secret
  content.
- Explicit memories activate immediately; inferred memories require promotion.
- Confidence and importance stay within `0..1`.
- Repeated observations increase evidence without duplicating active records.
- Corrections supersede conflicts; forgotten memories do not resurrect.
- Retrieval scoring is deterministic and respects scope and lifecycle status.
- Existing SQLite databases migrate additively.

### Interactive Tests

- Lightweight conversation receives relevant user memory and creates no trace.
- Ordinary chat stores no raw transcript.
- Explicit remember and forget operations update MemoryStore without Agent run.
- Personal and workflow memory questions report real records accurately.
- `/memory` commands list, search, forget, and delete the intended records.
- `--no-memory` disables conversation learning and memory writes while allowing
  ordinary in-process conversation history.

### Regression Tests

- Workspace tasks still enter `Agent.run()` and preserve trace behavior.
- Procedural memory extraction remains tied to successful audited Skill runs.
- Intent-classification failure still fails closed.
- Existing top-level memory CLI commands remain compatible.
- Full tests and `git diff --check` pass.

## Acceptance Criteria

1. After MiniCode learns a stable preference, a later CLI session can recall it.
2. `What do you remember about me?` reports only active personal memories from
   SQLite and does not claim conversation history as long-term memory.
3. `What workflow memories do you have?` reports stored procedural memories.
4. Explicit remember, correction, forget, inspection, and ordinary conversation
   create no Agent trace or run row.
5. Inferred memories are scored and governed before activation.
6. Secrets and temporary state are never promoted or injected.
7. Current instructions and project rules override recalled memories.
8. The user can inspect and remove memories from both interactive and top-level
   CLI commands.

