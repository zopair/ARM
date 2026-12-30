# Pre-cycle verification

2026-12-31. Pinned version: **3f3782c0c960f5b8b375e85dd7aeed8a23f53b58** (short
`3f3782c`), branch `feat/harness-integration-2026-12-31`, PR #17.

RESULT: PASS

Pinned SHA: 3f3782c0c960f5b8b375e85dd7aeed8a23f53b58

The suite below was run in a **clean clone** at that commit, not in the working
tree: `git clone --branch feat/harness-integration-2026-12-31`, `git rev-parse HEAD`
→ `3f3782c...`, then `python -m unittest discover -s tests`.

```
Ran 364 tests in 17.922s

OK (skipped=3)
```

364 tests, 0 failures, 0 errors, 3 skipped. The three skips are pre-existing
environment skips, not tests disabled for this run.

## Checks

| Check | Evidence | Result |
| --- | --- | --- |
| SHA matches PR #17 head | `api.github.com/repos/zopair/ARM/pulls/17` head_sha equals the pinned SHA; the verification clone's HEAD equals it | pass |
| Full suite on the pinned SHA | clean clone, 364 tests, 0 failed, 0 errors, 3 skipped | pass |
| Detector, classification and acceptance read a sealed reference, not the candidate | `arm/reference.seal` copies the measuring code and the evaluator's scenarios into a private directory and records the commit plus a content fingerprint; `evaluate_evolution` seals before any judgement; `reference_architecture` / `reference_evaluation_summary` take `reference_root` | pass |
| A candidate's sabotaged copies change nothing | `tests/test_reference_isolation.py`: replacing the candidate's `arm/architecture.py`, `arm/benchmark.py` and `arm/self_development.py` with versions that report nothing leaves the reference summary identical | pass |
| A later edit to the tree the seal was cut from changes nothing | same file: after that tree is rewritten to report nothing, the sealed reference returns the same summary | pass |
| Evidence cannot be rewritten or deleted | `tests/test_report_safety.py`: findings cannot be deleted, a protected finding cannot be reclassified, penalty weights cannot change, `reports/versions.json` cannot be edited or deleted, a report contradicting the evaluator is flagged | pass |
| Every result is bound to a version | `arm/cycle_record`: `verdict_without_a_version` and `verdict_from_another_version`; the cycle writes `evidence_sha` and the prepare-stage `sha` from the sealed reference | pass |
| Restore proves content, not the record | `tests/test_versions_restore.py` (4 tests); clean-clone gen6 recomputes to `d4159c394ac1...` from the restored bytes and matches the record; a tampered restore mismatches | pass |

## What this does not prove

- Nothing about ARM's capability. No cycle has run on this SHA. The provider's free
  tier refused one at 00:09 and no candidate exists.
- The seal isolates the code and the scenarios from the candidate and from later
  edits to the working tree. It does not isolate the interpreter and it does not
  make the measuring code correct.
- The suite proves what the tests assert. It does not prove that the widened
  thresholds (300/80/12) or the scenario contents are the right ones.
