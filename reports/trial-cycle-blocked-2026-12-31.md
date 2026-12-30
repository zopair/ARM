# The trial cycle, blocked by the provider's free limit

2026-12-31 00:09 EET, run 52850022634 (PR #14, commit `1f4f28e`). The
code-writing-layer job reached the model and the provider refused:

> Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep
> going, or switch models. (`FreeUsageLimitError`, status 429, `retryAfterMs`
> 4232000)

That is 70 minutes from 00:09, so the earliest retry is about 01:20 EET. The job
stopped in 21 seconds. No plan was revised, no file was written, no candidate
exists: the cycle produced nothing to judge, and nothing here is evidence about
ARM's capability.

The same run's `test (3.10)` and `test (3.12)` legs passed, which is the CI proof
for the tracks and the execution cap on this branch.

## What the run did prove

The new step ran after the failed cycle, on the tree the cycle left behind, and
refused to invent a result:

- `stable: true`, `unstable_tracks: []` on all five track runs.
- planning 0.0 on the untouched candidate: a plan whose tasks are all pending
  executed nothing, and the total is capped by execution.
- memory 0.6667 on the clean library, 0.0 on the tampered one, 0.0 on the empty
  one, 0.0 on the candidate's own empty library.
- The report was written to `reports/tracks-trial-52850022634.json` and kept with
  the run's artifacts (`self-development-cycle-52850022634`, 297 KB).

So the measurement runs inside the cycle's own job, from the candidate tree, and a
cycle that produced nothing scores nothing rather than being skipped.

## What is still owed

A real trial cycle: the model has to write something, the harness has to judge it
against the benchmark and both tracks on an identical baseline and candidate, and
only then can anything be said about ARM's planning or memory. That needs the free
limit to reset, and it is a retry, not a redesign.

The retry is a push to `feat/evaluation-tracks-2026-12-30` (which triggers the
cycle on PR #14). If the limit is still in force, the next step is his decision:
wait again, or connect a provider that is not on a free tier.
