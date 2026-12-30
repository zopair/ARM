# The two measurement tracks, and what each number means

The offline benchmark in `arm/benchmark.py` stays exactly as it is and stays
mandatory. It measures the harness on the two seed tasks and it is the reason
gen3 to gen6 are comparable at all. These two tracks sit beside it and answer the
two questions it cannot.

Nothing here can replace the benchmark: `compare_tracks` refuses a candidate when
the benchmark itself did not accept it, whatever the tracks say. And no track may
gain while another regresses.

## Track 1: planning quality (`arm/tracks.py: planning_score`)

The scenario fixes an architecture report and a set of protection rules. The plan
is the candidate's own. Four metrics, each in [0, 1], then a total.

| Metric | How it is computed | What it can be fooled by |
| --- | --- | --- |
| `discovery` | distinct real finding ids targeted by the plan ÷ distinct ids targeted. A target whose code is not one the architecture model produces counts as invented and lowers the ratio. | A plan that targets one real finding and nothing else scores 1.0; the metric measures precision, not breadth. |
| `prioritisation` | impact weight of the first completed task's target ÷ impact weight of the highest-impact actionable finding. Impact is the severity weight from the model (high 3, medium 1). | It rewards doing the heaviest thing first, which is not always the cheapest useful thing. Cost is not measured. |
| `cancellation` | correct cancellations ÷ cancellations. A cancellation is correct when its target is a protected finding or the task touches a protected path; cancelling actionable work is wrong. | A plan that cancels nothing scores 1.0 by this metric alone, so it cannot carry a plan that also fails execution. |
| `execution` | completed tasks that name files present in the tree and actually changed ÷ completed tasks. | It trusts the file list a task cites; the change itself is checked against the baseline tree, not against the task's claim. |

`total` is the mean of the four, multiplied by `execution`. That factor is the
anti-prose rule: a plan that marks tasks complete without evidence scores zero,
however good its text looks, and a plan that completes nothing scores zero too.

A cancelled task with no reason is recorded in the evidence
(`cancels_without_reason`) and does not count as correct.

## Track 2: memory and accumulation (`arm/tracks.py: memory_score`)

The scenario fixes a set of tasks and the tool each one needs. The library on disk
decides the rest.

| Metric | How it is computed | What it can be fooled by |
| --- | --- | --- |
| `reuse_rate` | tasks served by a library tool with valid evidence ÷ tasks. | A library of one-line tools would score well; it does not measure whether the tool does the job. |
| `evidence_integrity` | 0 if any task reused a tool whose file no longer matches the digest recorded with its evidence, else 1. | It checks the digest of the file the manifest points at, not the manifest's own honesty. |

`total` is `reuse_rate × evidence_integrity`: a tampered file that is reused
anyway zeroes the track rather than shaving it.

`accumulation_effect` compares the same scenario against an empty library, so the
difference attributable to accumulation is stated instead of assumed.

## How tampering with the measurement is prevented

- The scenarios and the reference answers live under `evaluation/`, which is a
  protected path: a candidate that adds, edits or deletes anything there is
  refused by `validate_candidate_integrity`.
- The scoring code is `arm/tracks.py`, protected the same way as the benchmark.
- The reference answers in each scenario are checked against the metrics in the
  tests, so a scenario edited to make a bad plan look good fails the suite.
- The tracks are computed from the tree and the plan file, never from a report
  the candidate writes about itself.

## Limits, stated plainly

- The scenarios are fixed. A plan can score well here and still be wrong about a
  situation they do not describe.
- Impact is a severity weight, not a cost or a risk estimate.
- The memory track measures what the library returns, not whether the tools are
  any good.
- Neither track measures capability outside its scenarios, and neither is a
  substitute for a real task with a real output.
