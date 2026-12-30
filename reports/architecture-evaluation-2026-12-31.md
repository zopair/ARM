# Architecture evaluation: root cause, the fix, and what it now measures

2026-12-31. Branch `feat/architecture-evaluation-2026-12-31`, from the gen6
gap-closure base `1a04261`. Separate from the measurement tracks, so each change
can be reviewed on its own. Nothing merged to main, AEGIS untouched.

## Root cause

The detector in `arm/architecture.py` reports three kinds of defect: a module over
500 source lines, a module with four or more internal imports, and an import
cycle. At this base it reports three findings:

| Finding | File | In a file a candidate may change? |
| --- | --- | --- |
| `high_fan_out:arm.cli` (13 internal imports) | `arm/cli.py` | no, protected |
| `large_module:arm.self_development` (546 lines) | `arm/self_development.py` | no, protected |
| `high_fan_out:arm.self_development` (4 internal imports) | `arm/self_development.py` | no, protected |

So the penalty the benchmark scores, 3, is made entirely of defects in files the
integrity gate forbids a candidate to touch. No candidate can move it, whatever it
builds. That is the concrete reason three candidates in a row came back
`no_measurable_improvement` on the structural dimension: the measurement was not
blind to their work, it was pointed at work nobody is allowed to do.

Two facts about the detector made this worse:

1. Its thresholds are absolute and high. `arm/providers/opencode.py` is 411 lines
   and `arm/providers/gemini.py` 375: both are the largest modules a candidate
   *can* change, and both sit under the 500-line line.
2. It had no measure of a single function's size, which is where a module's real
   tangle lives. `arm/cli.py:main` is 318 lines, and the largest writable
   functions are `development_plan.build_development_plan` at 95 and
   `rotation_call.ask` at 81.

## What changed

Widening, in `arm/architecture.py`, with fixed thresholds in the code:

| Rule | Threshold | Why |
| --- | --- | --- |
| `large_module_widened` | 300 source lines | catches the biggest writable modules the 500-line rule misses |
| `long_function_widened` | 80 lines in one function | the unit that actually hides responsibilities |
| `wide_public_surface` | 12 top-level definitions | a module whose name no longer says what it holds |

The pass runs over every module under `arm/`, with no exclusion list, so
`arm/runner.py` and `arm/providers/*` are covered by the same rules as everything
else. Coverage means the rules apply; it does not mean a finding per file.
`arm/runner.py` is covered and currently has none.

Separation of monitoring from fixability, also in `arm/architecture.py`:

- `classify_findings(report, rules)` splits every finding into actionable and
  protected, and keeps all of them. Nothing is dropped or hidden.
- `evaluation_summary(report, rules)` reports the legacy penalty, the protected
  share of it, the actionable share, and a separate list of actionable
  opportunities including the widened pass.
- `python -m arm evaluation` prints it.

The legacy findings and the legacy penalty are computed from the same list as
before, untouched. The widened findings live in a separate key
(`report["widened_findings"]`), so `arm/benchmark.py` and every number recorded for
gen3 to gen6 mean exactly what they meant. No threshold in the legacy pass moved.

## Metric definitions

| Metric | Computation | Limit |
| --- | --- | --- |
| `legacy_penalty` | severity weight of every legacy finding (high 3, medium 1) | unchanged; it counts protected defects, so it cannot fall until those files may change |
| `protected_penalty` | the part of the legacy penalty that sits in protected paths | a defect, not an excuse: it stays in the penalty |
| `actionable_penalty` | the part a candidate could remove | can be 0 while the penalty is 3, which is exactly the state today |
| `actionable_opportunities` | every actionable legacy finding plus every actionable widened finding, by `code:module` | a list, not a score: it says what could be done, not that doing it is worth the cost |

Thresholds are absolute and written in the module. They are not tuned per
generation, and a candidate cannot raise them for its own verdict: the reference
detector is the baseline's, run over the candidate tree
(`reference_architecture`).

## Tests, positive and negative

`tests/test_architecture_evaluation.py`, 11 tests, all passing. Full suite on this
branch: 294 tests, OK, 3 skipped.

- A defect in a writable module is found by the widened pass, and the legacy list
  stays empty for it: the old penalty is untouched.
- The widened pass runs over every module, including `arm/providers/*`; a small
  module with short functions is covered and yields nothing.
- A protected finding is still a finding: it appears in `protected_findings`, the
  legacy penalty still counts it, and the actionable list is empty.
- A protected prefix is honoured the same way as a protected file.
- Classification never drops a finding: actionable plus protected equals all.
- A fix that actually removes the defect shows up as removed: one 320-line module
  with a 320-line function becomes three 110-line modules with short functions, and
  the widened findings go to zero.
- Moving the defect is not a fix: renaming the module keeps the same findings under
  the new name.
- A candidate cannot quiet its own detector: with a candidate copy whose thresholds
  are raised to 10^9, the reference detector run from the baseline still reports
  the defect.
- A protected edit is still refused by the integrity gate.

## What this proves, and what it does not

Proven, by test and by running the command on this tree:

- The penalty of 3 at this base is 3 protected defects and 0 actionable ones.
- There are 9 actionable opportunities on this branch (10 on the tracks branch,
  which also has `arm/tracks.py`), including four inside `arm/providers/*` and one
  in `arm/development_plan.py`.
- The old penalty and the old findings are byte-identical to before this change.
- A candidate that fixes a real defect shows it removed; a candidate that renames
  or hides it does not.

Not proven:

- That fixing any of these opportunities improves ARM. The list says what is
  fixable; whether a fix is worth making is still measured by the benchmark and the
  tracks, on a real cycle.
- That the thresholds are right. They are fixed and documented, not validated
  against an outcome; 300/80/12 are a starting point a later generation may argue
  with, in a change of its own.

## Next

Phase 2: the harness architecture, with the planning and memory tracks already
built as its first two layers. The real cycle, independent evaluation, archiving
and restore verification stay pending: the provider's free tier answered 429 with a
70-minute retry at 00:09, so no cycle has run since. Nothing is called gen7.
