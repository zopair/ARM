# Forensic repair, accepted cycle, durable archive and restore

2026-12-31. Branch `feat/forensic-repair-2026-12-31`, based on the documented PR #20
head `c004a7663e48dc4346ad92c74636a70afc73cc82`. Commits: `b297459` (gate contract and
attempt-log callers), `620dfc5` (cycle-record skips and the run summary), `f5a7ced`
(durable archive), `1cc3bbf` (restore verification), `5563950` (one-shot record path).

# A. Structural Architecture & Harness Integrity — PASS

| Item | Evidence |
| --- | --- |
| Suite, Python 3.10.12 | 399 tests, 0 failures, 0 errors, 3 skipped |
| Suite, Python 3.12 | CI run 52960448054 on PR #21: `test (3.12)` passed, `test (3.10)` passed (at `b297459`) |
| Entry point | `python -m arm run-all tasks`: both seed tasks complete, isolation process/scrubbed-env/socket-block/fs-confine/no-process, output written |
| Mandatory benchmark | 2/2 tasks, 2 exact matches, reuse 0.5, architecture penalty 3, median 542.67 ms |
| Cycle record | replay of a one-shot result now reports all six stages; 20 tests in `tests/test_cycle_record.py` |
| Harness layers | eight layers exercised on real inputs (`tests/test_layer_function.py`) |

Root cause 1, fixed in `b297459`: `ruff_gate` raised `FileNotFoundError` out of
`_readable_copy` for a path that does not exist, instead of returning a verdict, so a
batch executor lost every gate in the batch. Found while reproducing it: `bandit_gate`
returned `passed=True` for a path that does not exist — a gate that read nothing
reported success. Both now return a failed gate with a clear detail. Tests written and
run before the fix: 3 errors and 1 failure; green after.

Root cause 2, fixed in `b297459`: the attempt log's own tests never exercised the
runner's calls into it, so a changed signature kept every test green while the first
benchmark task died with `AttemptLog.append() got an unexpected keyword argument
'provider'`. `tests/test_attempt_log_integration.py` runs a real seed task through
`run_task`, and a static guard checks every `append` keyword at the real call sites
against the signature. Proven non-vacuous by reintroducing the break.

Root cause 3, fixed in `5563950`: the record was assembled from a staged state file,
so a one-shot cycle recorded only the stages it happened to have. `from_result` now
builds the record from what the cycle returned, for both paths, and the CLI uses it.

# B. Security & Evaluator Integrity — PASS

| Item | Evidence |
| --- | --- |
| Report safety | findings cannot be deleted or reclassified, weights cannot change, `reports/versions.json` cannot be edited or deleted (`tests/test_report_safety.py`) |
| Reference isolation | a candidate's sabotaged `architecture.py`, `benchmark.py`, `self_development.py` and a rewritten sealed-from tree both leave the verdict identical (`tests/test_reference_isolation.py`) |
| SHA binding | a verdict without `evidence_sha`, or from another SHA, is refused (`arm/cycle_record.py`) |
| Restore proof | fingerprints recomputed from restored bytes, never read out of a record (`tests/test_versions_restore.py`) |
| Accepted candidate | integrity PASS with 0 violations; it touched `arm/run_state.py`, `arm/agent_tools/parallel_gates.py` and `tests/test_parallel_gates.py`, none protected |

No evaluator, benchmark, weight or scenario was changed in this pass. The only gate
change made anything stricter: a missing tool now fails where it used to pass.

# C. Autonomous Self-Development Cycle — PASS

Run 52960448054, job 163971749810, artifact 18327734804. Provider `opencode`, model
`opencode/deepseek-v4.1-flash-free`, reference SHA
`1a0a3e2c58d29c8ab650c1e8550b04dc7e81ffae`, reference fingerprint `be8c7ac7…` over 65
files. ARM chose the work: it built a parallel promotion-gate runner, changed
`arm/run_state.py` to support it, and wrote its own test.

| Gate | Result |
| --- | --- |
| Integrity | PASS |
| Regression | PASS |
| Execution proof | PASS — its test imports the tool, calls it, asserts, and passes |
| Benchmark | IMPROVED, accepted with no reasons |
| Tracks | accepted; planning 0.00 → 0.6667, memory 0.00 → 0.00 |
| Decision | ACCEPT, no reasons |

Durable archive: `reports/versions/ci-52960448054/` — `manifest.json` with the run, job
and artifact ids, provider and model, reference SHA and fingerprint, the decision with
each gate's result, and a SHA-256 and byte count per accepted file; the evaluator's
original report; and the three accepted files at their repository paths.

Restore, from a clean clone outside the working tree (`restore-verification.json`):
checked out the recorded base `1a0a3e2`, applied the three archived files, recomputed
their SHA-256 and compared with the manifest — all three match; the only changes
against the base are those three files, nothing missing and nothing unexpected; the
candidate's own test file passes (7 tests); the full suite on the restored tree passes
(401 tests, 3 skipped).

# Kept separate, as asked

- **Accepted under the current benchmark**: yes, 2/2 seed tasks with an improved
  median and a passing regression suite.
- **Speed of the execution path**: the benchmark improved; the exact per-run medians
  are in the archived report, and the earlier cycles' numbers are not comparable to it
  because they ran on different providers and trees.
- **Planning metric**: 0.00 → 0.6667 on the fixed scenario. That is a measure of the
  plan ARM wrote and executed on its own tree, not a claim about planning in general.
- **Full autonomy**: proven in the narrow sense that ARM picked the capability, built
  the tool, wrote the test and made it pass with no task handed to it.
- **General capability outside the two benchmark tasks**: **not proven**. Two seed
  tasks and one accepted candidate are not a measure of general ability, and nothing
  here should be read as one.

# What is not proven, and the remaining limits

- The accepted cycle's own record carries `accepted_without_a_restore_check`, by
  design: acceptance happened in CI before any restore was attempted. The restore was
  proven afterwards, separately, in `restore-verification.json`. Rewriting the cycle's
  record to look complete would have destroyed that distinction.
- The Python 3.12 leg is proven in CI at `b297459`; the commits after it were pushed
  after that run, and their 3.12 result is the next CI run's to report.
- The architecture penalty stays 3, all protected. It is not a gate, and the accepted
  candidate did not change it.
- Nothing was merged to main, AEGIS was not touched, no prior evidence was modified,
  and no new cycle was started.
