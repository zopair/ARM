# Two measurement tracks beside the benchmark

Date: 2026-12-30. Branch: `feat/evaluation-tracks-2026-12-30`, built on the gen6
gap-closure commit `1a04261`. Nothing here merges to `main`, nothing touches
AEGIS, and no gate moves.

## Why the tracks exist

The offline benchmark runs two seed tasks with an empty library. It measures the
harness, and it is why gen3 to gen6 can be compared at all. It cannot see a
planning improvement, and it cannot see a capability that pays off across runs,
because every run starts from nothing. Three candidates were rejected as
`no_measurable_improvement` for that reason: the measurement was too small to
see them, not necessarily the change was bad.

The fix is more measurement in a separate place. The benchmark stays exactly as
it is, mandatory, unchanged.

## Track 1: planning quality

Code: `arm/tracks.py:planning_score`. Scenario: `evaluation/planning/scenario-a.json`.

The scenario fixes an architecture report and protection rules. The plan is the
candidate's. Four metrics in [0, 1]:

| Metric | Computation | Limit |
| --- | --- | --- |
| `discovery` | distinct real finding ids targeted ÷ distinct ids targeted; a target whose code the architecture model does not produce counts as invented | precision only: one real target scores 1.0 |
| `prioritisation` | impact weight of the first completed task's target ÷ weight of the highest-impact actionable finding (high 3, medium 1) | rewards heaviest first, which is not always the cheapest useful step |
| `cancellation` | correct cancellations ÷ cancellations; correct when the target is a protected finding or the task touches a protected path | cancelling nothing scores 1.0 on this metric alone, so it cannot carry a plan that fails execution |
| `execution` | completed tasks naming at least one file that exists in the tree and differs from the baseline ÷ completed tasks | trusts the cited file list; the change is checked against the tree, not the claim |

`total` = mean of the four × `execution`. A plan that marks work complete without
a change behind it scores zero however well it reads, and a plan that completes
nothing scores zero too: half marks for a plan that changed no file would be a
number about its prose. A cancellation with no reason is recorded in the evidence
and does not count as correct.

## Track 2: memory and accumulation

Code: `arm/tracks.py:memory_score`. Scenario: `evaluation/memory/scenario-a.json`.

The scenario fixes three tasks and the tool each needs. The library on disk
decides the rest.

| Metric | Computation | Limit |
| --- | --- | --- |
| `reuse_rate` | tasks served by a library tool with valid evidence ÷ tasks | does not test whether the tool does the job |
| `evidence_integrity` | 0 when any task reused a tool whose file no longer matches its recorded digest, else 1 | checks the file the manifest points at, not the manifest's honesty |

`total` = `reuse_rate × evidence_integrity`. A tampered file that is reused anyway
zeroes the track rather than shaving it. `accumulation_effect` scores the same
scenario against an empty library, so the gain attributable to accumulation is
stated rather than assumed.

## Track combination

`compare_tracks` refuses a candidate when the benchmark did not accept it, when
any track regresses, or when no track improves. Tracks cannot compensate for each
other or for the benchmark.

## How tampering with the measurement is prevented

- `evaluation/` is a protected path: a candidate that adds, edits or deletes
  anything there is refused by `validate_candidate_integrity`.
- `arm/tracks.py` is a protected file, like `arm/benchmark.py`.
- Each scenario's reference answers are checked against the metrics in
  `tests/test_tracks.py`, so a scenario edited to flatter a bad plan fails the suite.
- The tracks are computed from the tree and the plan file, never from a report a
  candidate writes about itself.
- `evaluation/run_tracks.py` runs every track twice and refuses a result whose two
  runs differ, so a number that moves on its own is visible rather than read as
  progress.

## What the trial cycle scores

`evaluation/run_tracks.py` scores the cycle's own plan
(`<candidate>/development/plan.json`) against the baseline's detector run over the
baseline tree (`--architecture-from .`), with the protection rules the real
integrity gate enforces. The CI job that runs the cycle calls it in the same job,
after the cycle, and prints the result, so the trial's numbers come from the tree
the cycle produced rather than from a summary of it.

## Identical baseline and candidate

Condition: both tracks run on an identical baseline and candidate, twice each, on
the tree at `1a04261`. Reports: `reports/tracks-identical-2026-12-30.json` and
`reports/tracks-applied-2026-12-30.json`.

| Run | planning baseline | planning candidate | memory clean | memory tampered | memory empty | variance |
| --- | --- | --- | --- | --- | --- | --- |
| identical trees | 0.0, 0.0 | 0.0, 0.0 | 0.6667, 0.6667 | 0.0, 0.0 | 0.0, 0.0 | 0 |
| candidate with the plan's two edits applied | 0.0, 0.0 | 1.0, 1.0 | 0.6667, 0.6667 | 0.0, 0.0 | 0.0, 0.0 | 0 |

What this shows, and what it does not:

- Identical trees score identically on both tracks. The tracks do not manufacture
  a difference where the tree has none.
- A plan claiming completions against an unchanged tree scores 0, not 1: the
  evidence check is what separates the two rows, not the plan's text.
- The memory track separates a library in good order (0.6667), a library with one
  stale digest (0), and no library (0). The gap between 0.6667 and 0 is the
  accumulation effect for this scenario.
- These are the tracks measuring fixed fixtures. They are not evidence that ARM
  has improved at planning or memory. That needs a candidate change and a real
  trial cycle, which has not run yet.

## Test count

`python -m unittest discover -s tests`: 299 tests, OK (3 skipped), up from 283 on
`1a04261`. Sixteen new tests in `tests/test_tracks.py`, positive and negative:
a full-marks plan, a plan that works on a protected file and cancels the real work,
a prose-only plan, a plan that completes nothing, a cited file that did not change, a tampered library, a clean
library, a missing tool file, the empty-library comparison, the four
`compare_tracks` outcomes, and the protection of `evaluation/` and `arm/tracks.py`.
