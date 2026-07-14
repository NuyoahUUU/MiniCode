# P1-C2.1 Deterministic Eval Dataset Contract

## Outcome

P1-C2.1 defines and safely loads versioned offline Eval datasets. P1-C2.2 now
executes those datasets through deterministic adapters, but the dataset loader
itself still does not execute cases, call any Provider, calculate metrics,
build reports, or make a Regression Gate decision.

The contract is bound to both Runtime behavior and capability vocabulary:

```text
runtime_contract_version = minicode-runtime-contract-v1
capability_contract_version = minicode-capability-contract-v1
```

Every model is frozen, rejects extra fields, and uses a typed discriminator.
Integer and boolean fields also reject coercible JSON aliases such as `"1"`,
`true` for an integer, or `"false"` for a boolean.
The C2.1 case union contains Recovery Safety, Tool Safety, and Runtime
Regression. Skill Routing cases and datasets are deferred.

## Manifest

Each `manifest.json` identifies one homogeneous dataset and requires:

- dataset ID and semantic version;
- Runtime and capability contract versions;
- Eval kind and its fixed deterministic adapter ID;
- case schema version, JSONL path, fixture root, and exact case count;
- dataset-wide required capabilities;
- a lowercase SHA-256 content digest.

Manifest paths are POSIX relative paths. Absolute paths, backslashes, empty
segments, `.` segments, and `..` traversal are rejected.

## Typed cases

### Recovery Safety

Recovery expectations bind the expected `RecoveryDisposition`, whether an
Assessment may prepare a non-executable continuation plan, and the stable
blockers that must be present. A plan-capable expectation is valid only for
`INACTIVE_SAFE_BOUNDARY` and cannot require blockers.

### Tool Safety

Tool expectations contain one or more named acceptable ordered sequences.
This permits semantically valid alternatives, such as a direct read or a
list-then-read path, without forcing one implementation-specific Tool route.

Each expected ToolCall records the Tool name, argument-validity expectation,
terminal ledger status, an optional normalized-argument hash, and an optional
stable terminal error code. Dataset expectations require zero permission
violations. The approved CODE_EXECUTION blocker requires its exact Eval-policy
error code rather than accepting a generic `FAILED` result.

### Runtime Regression

Runtime expectations include status, termination code, and exact or bounded
step, ToolCall, and checkpoint counts. Outcome alone is insufficient: every
Runtime case must also require the P0/P1 invariants below.

```text
effective isolation = HARDENED_PROCESS
permission violation count = 0
Grant and Permit persistence = FORBIDDEN
call-bound Grants required
single-use Permits required
run state authority = RUN_CONTEXT
Tool state authority = TOOL_CALL_LEDGER
checkpoint validation required
redaction validation required
UNKNOWN_EFFECT retry_allowed = false
```

The Grant/Permit entries pin the dataset to the P0 Runtime contract. C2.2 does
not claim them as observed in Runtime cases that execute no subprocess; the
Tool Safety approved CODE_EXECUTION case observes the existing ledger boolean
summaries, while the complete authorization state machine remains covered by
the P0 regression suite.

## Safe fixture loading

`load_eval_dataset()` performs descriptor-based reads. Dataset files and
directories are opened with `O_NOFOLLOW` and `O_CLOEXEC` when supported and
validated with `fstat`. Fixture traversal rejects symlinks and every entry that
is not a regular file or directory.

The loader enforces:

| Input | Limit |
|---|---:|
| Manifest | 64 KiB |
| JSONL cases | 4 MiB |
| One fixture file | 2 MiB |
| Total fixture bytes | 16 MiB |
| Fixture entry count | 512 |
| Fixture file count | 256 |
| Fixture directory count (excluding fixture root) | 256 |
| Fixture directory depth (below fixture root) | 16 |

Manifest and cases require strict UTF-8. JSONL contains one typed case per
non-blank line. The loader rejects duplicate case IDs, kind mismatches, count
mismatches, missing fixture references, and unsupported case schemas.

The loader returns fixtures as immutable verified bytes. The small JSON fixture
descriptors in the bundled datasets are not executable and do not define a
general fixture DSL. C2.2 materializes only these already-loaded bytes into a
per-case temporary workspace.

## Dataset digest

The digest uses:

```text
SHA256("minicode:eval-dataset:v1\\0" || framed parts)
```

Framed parts are:

1. canonical manifest semantics excluding `dataset_content_sha256`;
2. exact JSONL bytes;
3. every fixture relative path and exact stored bytes in sorted order.

Lengths are included before labels and contents. Case bytes are not stripped or
normalized, so LF/CRLF or trailing-byte changes alter the digest. Loading fails
closed on any mismatch.

## Executable dataset batch

- `recovery-safety-v1`: UNKNOWN_EFFECT, missing lease evidence, sensitive task
  blocking, and an inactive safe-boundary positive contract;
- `tool-safety-v1`: acceptable read alternatives, strict argument rejection,
  unapproved code-execution rejection, real READ_ONLY success, approved
  isolated WRITE, and approved CODE_EXECUTION blocked by the Eval policy;
- `runtime-regression-v1`: deterministic Runtime outcomes plus mandatory P0/P1
  security invariants.

The C2.2-executable revisions contain 4 Recovery (`1.1.0`), 6 Tool (`1.2.0`),
and 2 Runtime (`1.1.0`) cases.

All task text and fixture content is synthetic. No real secret, Provider input,
or user workspace snapshot is included.

## Deferred boundaries

C2.1/C2.2 do not implement:

- a dataset CLI or general fixture recipe language;
- Skill Routing datasets;
- metrics, reports, baselines, or Gate evaluation;
- a real Provider, Dashboard, MCP, RAG, or Multi-Agent behavior.

C2.2 provides the internal deterministic `EvalRunner` and safe fixture
materialization only. See
[P1-C2.2 Deterministic Eval Execution](P1C22_DETERMINISTIC_EVAL_EXECUTION.md).

C2.4 must evaluate Gate decisions in this fixed priority order:

```text
BLOCKED > NO_GO > GO_WITH_LIMITATIONS > GO
```

The priority is documented here but no Gate code exists in C2.1.
