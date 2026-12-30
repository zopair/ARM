# The harness around ARM

ARM is the thing that changes. This is the apparatus that decides whether a change
was real, and it is deliberately outside ARM's reach: the scenarios, the reference
answers, the protected paths and the detector used for a verdict are all things a
candidate may not edit. ARM keeps its freedom to choose what to work on; the
harness keeps the right to say whether it worked.

Eight layers, each with one entry point. `tests/test_harness_contract.py` fails if
a layer named here is missing from the code, so this document cannot drift ahead of
the implementation.

| Layer | Entry point | What it proves | State |
| --- | --- | --- | --- |
| planning | `arm.development_plan.build_development_plan`, `arm.tracks.planning_score` | a plan is a list of tasks with named targets, and a plan counts only for what it executed | built (tracks on their own branch) |
| execution | `arm.self_development.evaluate_evolution` | a completed task counts only with evidence a tree can be checked for: a new tool, an import, a call, an assertion, a pass | built |
| memory | `arm.library.Library`, `arm.tracks.memory_score` | a tool and its evidence survive a run, and a file that changed since its evidence is not reused | built |
| independent_evaluation | `arm.architecture.reference_architecture`, `arm.benchmark.run_benchmark_pair` | the verdict is computed by the baseline's detector and the baseline's benchmark, never by the candidate's copy | built |
| safety_and_integrity | `arm.self_development.validate_candidate_integrity` | protected files, tests, workflows, fixtures and the evaluation cannot be added to, edited or deleted | built |
| regression | `arm.benchmark.compare_benchmarks` | a candidate is refused when a capability that already passed stops passing | built |
| observability | `arm.logs.AttemptLog`, `arm.cycle_record.CycleRecord` | every run leaves a line that can be read back, and every cycle leaves one record with its plan, changes, evidence, verdict and reasons, from which the cycle can be replayed | built |
| self_evolution | `arm.self_development.self_improve` | ARM runs its own cycle, builds its own plan, and picks the capability it works on | built, staged and resumable |

## The rules the layers enforce together

1. The offline benchmark stays mandatory and unchanged, so gen3 to gen6 remain
   comparable. `compare_tracks` refuses a candidate whose benchmark did not accept
   it, whatever the tracks say. The benchmark's structural penalty stays visible at
   its recorded value and is not a gate: it counts protected defects, and a
   candidate is not asked to lower a number whose causes it may not touch.
2. No track compensates for another. A gain on planning with a loss on memory is a
   refusal, not an average.
3. Acceptance is one decision, in `arm.self_development.decide`: the benchmark must
   accept, the tracks must accept, nothing may regress, the execution proof must
   pass, the tree must be intact, and an unmeasured track is a refusal. A plan's
   text is not achievement. The planning total is multiplied by execution,
   so a plan that changed no file scores zero.
4. A reused tool must still match the digest recorded with its evidence. A tampered
   file that gets reused zeroes the memory track.
5. Protected defects stay visible. The legacy penalty still counts them; a second
   measure, `actionable_opportunities`, says what a candidate could actually fix.
6. The evaluator's inputs are protected: `evaluation/`, `tests/`,
   `.github/workflows/`, `fixtures/`, `reports/versions.json`, and the harness
   modules themselves.
7. A candidate may improve the analyser. The verdict never reads the candidate's
   copy: `reference_architecture` runs the baseline's detector over the candidate
   tree, and the detector's own tests are protected.

## What is not built yet

- The cycle record is written by the cycle itself and checks its own verdict against
  its own evidence (a record that says accepted while its benchmark rejected, or
  while a track regressed, or with no archive and no restore, is flagged). What is
  still missing is a record from a cycle that actually finished.
- Harness safety tests against the harness itself are partial: the contract test
  above covers presence and protection, and the tamper tests cover the files. There
  is no test yet that a candidate cannot weaken a *report* rather than a file.
- The real cycle has not run since the provider's free tier answered 429, so every
  layer here is proven by its own tests and by the failed cycle's own behavior, not
  by a completed improvement.
