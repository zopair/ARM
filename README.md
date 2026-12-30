# ARM

ARM is an execution arm. You give it a command. It states what success looks like before it starts, looks for a tool it already has, searches free sources when its library has nothing, builds only the missing piece, tests that piece in isolation, logs the attempt, and keeps the tool in its own library so the next task does not repeat the work.

It is not a chat agent and it does not make decisions for anyone. It takes a task file, runs it, and leaves evidence behind.

## Order of work

1. **State the acceptance criteria first.** The input, the exact output, and the conditions for success. A task file without them is refused.
2. **Search the library index.** Keywords, capability, purpose. If a tool fits, use it as it is.
3. **Search free open-source sources.** Only when the library has no hit.
4. **Build the gap.** Only when nothing fits. The exact need is named, the analogue it mimics is named, and only the missing piece is written.
5. **Test in isolation.** The tool runs in its own process, with a scrubbed environment, the network blocked, a known input and a known expected output.
6. **Log the attempt.** One JSON object per line in `logs/attempts.jsonl`.
7. **Promote and run.** A tool that passed enters the library. A tool that failed is never promoted.

## Layout

```
arm/                    the harness
  task.py               task file and acceptance criteria, with validation
  library.py            manifest index: load, search, promote, record reuse
  sources.py            free source search: GitHub, PyPI, Hugging Face, with a status per source
  sandbox.py            isolated test runner
  gates.py              ruff, bandit and the isolation gate, recorded per attempt
  report.py             one table over every task, from the attempt log
  runner.py             plan -> lookup -> search -> build -> test -> log -> promote -> run
  cli.py                python -m arm
  providers/            model provider interface and the dry-run provider
    seed_tools/         the implementation the dry-run provider returns for the seed gap
library/
  manifest.json         the index ARM searches first
  tools/                promoted tools, one file each
tasks/                  task files with acceptance criteria
  trials/               ten trial tasks, kept out of the CI run
fixtures/               known inputs and known expected outputs
logs/                   attempts.jsonl, one line per attempt
reports/                attempts.md, the table written by `python -m arm report`
runs/                   task output, written at run time
tests/                  the test suite
```

## Task file

```json
{
  "id": "001-dedupe-supplier-emails",
  "command": "Remove duplicate supplier email addresses from the list, ignoring case, and keep the first occurrence of each address.",
  "acceptance": {
    "input": {"path": "fixtures/suppliers.txt", "format": "text/plain"},
    "output": {"path": "suppliers.unique.txt", "format": "text/plain"},
    "expected": {"path": "fixtures/suppliers.expected.txt"},
    "success": [
      "the output holds the 5 unique addresses and nothing else",
      "the kept copy of each address is the first one in the input"
    ]
  },
  "need": {
    "capability": "dedupe lines of text",
    "keywords": ["dedupe", "unique", "duplicates", "lines", "list"],
    "params": {"ignore_case": true, "keep": "first"}
  }
}
```

`acceptance.success` is the human-readable contract. `acceptance.expected` is the machine-checkable part the isolated test compares against. `need` is what the library is searched for, and `need.params` are passed to the tool unchanged.

## Library format

`library/manifest.json` holds one entry per tool:

```json
{
  "name": "dedupe_lines",
  "purpose": "Remove duplicate lines from text, keeping the first or the last occurrence.",
  "entry": "run",
  "inputs": ["text: str", "params: dict with ignore_case, keep, key_pattern"],
  "outputs": ["dict with output: str, kept: int, removed: int"],
  "keywords": ["dedupe", "unique", "duplicates", "lines", "list", "text", "urls"],
  "params": {"ignore_case": true, "keep": "first", "key_pattern": null},
  "test_status": "passed",
  "source": "built by ARM via dry-run provider (gap: dedupe lines of text)",
  "licence": "in-repo (no separate licence)",
  "added_at": "2026-12-30T02:31:00+00:00",
  "reuse_count": 1
}
```

Every tool exposes one entry point, `run(text, params)`, and returns a dict with a string `output`. That convention is what makes a tool runnable by the sandbox without per-tool wiring.

Search weighs a keyword hit at 3 and a hit in the purpose text at 1, so a later task with different inputs but the same need finds the same tool.

## Free source search

`arm/sources.py` searches three free sources. No key, no paid service, no
dependency: it uses `urllib` from the standard library.

| source | endpoint | what it gives |
| --- | --- | --- |
| GitHub | `api.github.com/search/repositories` | repositories, with the SPDX licence when the repo declares one |
| GitHub | `api.github.com/search/code` | code matches, only when a token is in `ARM_GITHUB_TOKEN` or `GITHUB_TOKEN`; an anonymous caller is refused with HTTP 401 |
| PyPI | `pypi.org/pypi/<name>/json` | one exact package name at a time, with summary, project URL and licence |
| Hugging Face | `huggingface.co/api/models` and `/api/datasets` | models and datasets, licence read from the `license:` tag |

Every hit is normalised to the same five fields:

```json
{"name": "dedupeio/dedupe", "url": "https://github.com/dedupeio/dedupe",
 "description": "A python library for accurate and scalable fuzzy matching...",
 "licence": "MIT", "source": "github"}
```

`licence` is `null` when the source does not state one; nothing is inferred.
The query is the single most specific word of the need, because the GitHub and
Hugging Face search APIs AND the terms they are given.

**Limits, per search:** 5 results per source, 8 seconds per request, one
repository request plus at most one code request, at most 3 PyPI name lookups,
one model and one dataset request. GitHub allows 10 search requests a minute
without a token and 30 with one, so a search is cheap and repeatable; PyPI has
no keyword search API, so its adapter looks up the package names the need
suggests and says so.

**When a source cannot answer, the search says which and carries on.** Each
source reports its own status, and the run log keeps it:

```
$ python -m arm search "dedupe lines of text"
query: dedupe
  github       rate_limited  0  GitHub's search quota is spent; it resets at 2026-12-30T03:20:00+00:00
               retry after 42s
  pypi         ok            1  1 package(s) found by exact name (dedupe); PyPI has no keyword search...
  huggingface  ok            6  6 result(s) for 'dedupe' across models and datasets
```

Statuses: `ok`, `empty` (the source answered and had nothing), `rate_limited`
(a 403 with the quota spent, or a 429, with the reset time and the seconds to
wait), `unreachable` (DNS, connection, TLS or timeout), `http_error` (any other
status, with the code), `skipped` (not attempted, and the reason), `not_found`
(PyPI: no such package). A rate-limited or unreachable source contributes no
results; the others still do, and `sources.searched` lists only the sources
that actually answered. If nothing answers, the reason starts with
`no source answered` and no result is invented.

`ARM_OFFLINE=1` turns the search off entirely: it contacts nothing and reports
`offline mode`, which is how the harness tests stay offline.

```
python -m arm search "dedupe lines of text" --limit 3
python -m arm search "parse a csv column" --json
python -m arm sources
```

`python -m arm sources` prints each source and its limit. A task run logs one
`source_search` line with the query, the result count, the status of every
source and the reason.

## The isolated test

`arm/sandbox.py` runs the tool in a subprocess with:

- its own scratch directory as the working directory
- an environment of `PATH`, `LANG`, `PYTHONIOENCODING`, `HOME`, `TMPDIR` and nothing else, so no secret can leak in
- a network namespace when `unshare -n` is available, and a blocked `socket` module in every case
- a timeout, 20 seconds by default
- the expected output compared byte for byte

Promotion happens only after a pass. A mismatch, a crash, a timeout or an attempt to open a socket refuses promotion and stops the task.

## Model provider

`arm/providers/base.py` defines the interface: `plan(task)` and `build(need)`.

`arm/providers/dry_run.py` implements it deterministically. It answers `plan` from the task itself and `build` from a small registry of seed implementations in `arm/providers/seed_tools/`. It makes no network call, needs no key and costs nothing, which is why the whole harness runs and its tests pass offline. No real provider is wired in this version.

## Run the example

```bash
python -m arm run tasks/001-dedupe-supplier-emails.task.json
python -m arm run tasks/002-dedupe-visited-urls.task.json
python -m arm library
```

Or both tasks in order, and then the report over every task:

```bash
python -m arm run-all tasks
python -m arm report
```

The first task finds no tool in the empty library, finds nothing in free sources, builds `dedupe_lines`, tests it in isolation, promotes it and runs it. The second task is a different job with different inputs, and it uses the same tool with different parameters (`ignore_case: false`, `keep: "last"`) without building anything:

```
task 001-dedupe-supplier-emails
  tool:      dedupe_lines (built)
  isolation: process,scrubbed-env,socket-block
  output:    runs/001-dedupe-supplier-emails/suppliers.unique.txt

task 002-dedupe-visited-urls
  tool:      dedupe_lines (library)
  isolation: process,scrubbed-env,socket-block
  output:    runs/002-dedupe-visited-urls/visited_urls.unique.txt
```

`logs/attempts.jsonl` shows the order: `plan`, `library_lookup`, `source_search`, `build`, `test`, `promote`, `run` for the first task; `plan`, `library_lookup`, `test`, `reuse`, `run` for the second. No `build` line appears twice.

## Tests

```bash
python -m unittest discover -s tests -v
```

The suite covers the task spec refusing work without acceptance criteria, the library index and its search, the sandbox refusing a mismatch, a network attempt, a timeout and a missing file, the environment scrub, the dry-run provider making no socket call, the full seed loop, reuse without rebuilding, and the `python -m arm` entry point running a task end to end.

The source search is tested from recorded responses in
`tests/fixtures/sources/` (one HTTP response per file, with the URL it came
from): the five-field shape, the licence extraction for each source, the result
cap, a spent GitHub quota, an HTTP error, an unreachable source, the case where
nothing answers, offline mode, and the runner logging each source's status.
Those tests replay the fixtures through a recorded transport, so the suite
opens no socket. One live smoke test hits the real APIs; it is skipped unless
`ARM_LIVE_TESTS=1` is set and the network answers:

```bash
ARM_LIVE_TESTS=1 python -m unittest tests.test_sources -v
```

## Trial tasks

`tasks/trials/` holds ten task files, each with its acceptance criteria and fixtures, written to fill the library once a real provider is wired in. They sit outside `tasks/` because the CI step runs every task directly under `tasks/`, and a task whose tool cannot be built yet would fail there. [docs/trial-tasks.md](docs/trial-tasks.md) lists the ten, the capability each one exercises and its acceptance criterion.

## The attempt record

Every run appends one `attempt` record to `logs/attempts.jsonl`, after its step records (`plan`, `library_lookup`, `source_search`, `build`, `test`, `promote`, `run`). One JSON object per line, append only, sorted keys, written even when the run fails.

| Field | Meaning |
| --- | --- |
| `ts` | when the record was written, UTC |
| `task` | the task id |
| `step` | `attempt` |
| `attempt` | 1 for the first run of that task, counting up on every later run |
| `task_type` | the task file's `type`: `dedupe`, `extract`, `format`, `classify`, `compare`, `merge`, `normalise`, `generate`, `validate`, or `general` when the file names none |
| `capability` | `need.capability`, the string the library was searched for |
| `acceptance.criteria` | `acceptance.success`, the conditions the task set before it ran |
| `acceptance.result` | `passed` when the tool's output matched `acceptance.expected` byte for byte, `failed` otherwise |
| `tool.name`, `tool.source` | the tool that ran and whether it came from the `library` or was `built` |
| `duration_ms` | wall-clock time of the whole run, in milliseconds |
| `model_calls` | model calls the provider counted; the dry-run provider makes none, so this is 0 until a real provider is wired |
| `gates.ruff`, `gates.bandit` | `passed`, `failed`, `not installed` or `not run` |
| `gates.isolation` | the isolated test: `passed`, `failed` or `not run` |
| `status` | `done` or `failed` |
| `blocker` | what stopped the run, or `null` |
| `cause` | the step the run stopped in, or `null` |
| `remedy` | what the harness did about it, or `none` |

The gates are recorded, not enforced: a failing gate is written down and the run continues. A gate that is not installed is recorded as `not installed`, because a gate that did not run is not a gate that passed. `ruff` runs with `--select E4,E7,E9,F` over the tool file and `bandit` with `-ll`, so the result does not move when either tool widens its default rule set. Install them with `pip install ruff bandit` to get real gate results; without them every attempt records `not installed`.

## Report

```bash
python -m arm report
python -m arm report --out reports/latest.md
```

It prints one table over every task in `tasks/` and `tasks/trials/`, and writes the same table to `reports/attempts.md`, so a number in a report can always be traced back to a line in `logs/attempts.jsonl`. The columns are Task, Type, Capability, Acceptance criterion, Acceptance result, Tool, Source, Duration (ms), Model calls, Gates, Attempts, Blocker, Cause and Remedy.

A task with no attempt yet shows `not run yet` in every column the log would have filled. A log written before the attempt record existed still reports what its step records support, and says `not recorded` for the rest. A half-written last line is skipped rather than crashing the report.

## Not built in this version

- A real model provider. Only the dry-run provider exists.
- Installing or adapting what the search finds: ARM reports a hit, it does not
  yet pull the package or repository in and wire it up.
- A keyword search for PyPI, which PyPI itself does not offer; the adapter
  looks up exact package names instead.
- Parallel tasks, retries and tool versioning.
- Any storage beyond the JSON manifest and the JSONL log.

## Requirements

Python 3.10 or newer. Standard library only. No paid service, no key, no model download.

## Licence

No licence is granted yet: the repository has no `LICENSE` file, so the default applies.
