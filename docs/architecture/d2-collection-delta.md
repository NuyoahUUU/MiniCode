# D2.3 Test Collection Delta

This audit compares the frozen D2.2 commit `6e4d0b2` with the D2.3 commit
`9c8101e` before D2.4 cleanup.

| Test collection | Nodes | Files | Passed baseline | Skipped | Delta explanation |
| --- | ---: | ---: | ---: | ---: | --- |
| D2.2 (`6e4d0b2`) | 937 | 83 | 923 | 14 | Frozen pre-evidence baseline |
| D2.3 (`9c8101e`) | 946 | 84 | 932 | 14 | Added 9 D2.3 Runtime Evidence characterization/invariant nodes |

The only file-level delta is:

| Test node/group | D2.2 | D2.3 | Reason | Coverage lost? |
| --- | ---: | ---: | --- | --- |
| `tests/test_d2_3_runtime_evidence_invariants.py` | 0 | 9 | New D2.3 characterization and boundary tests | No |

All 83 pre-existing test files have identical collected node counts between
the two commits. The passed count increased by nine, matching the nine new
D2.3 invariant nodes. No Runtime, Recovery, Eval, Context, Persistence, Trace,
or Checkpoint behavior coverage was removed.

```text
D2_3_TEST_COLLECTION_DELTA = EXPLAINED
COVERAGE_LOST = NO
```
