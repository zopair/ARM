# ARM

ARM is an execution arm. You give it a command. It states what success looks like before it starts, looks for a tool it already has, searches free sources when its library has nothing, builds only the missing piece, gates that piece before it may enter the library, logs the attempt, and keeps the tool so the next task does not repeat the work.

It is not a chat agent and it does not make decisions for anyone. It takes a task file, runs it, and leaves evidence behind.

## Order of work

1. **State the acceptance criteria first.** The input, the exact output, and the conditions for success. A task file without them is refused. Then plan a route to reach them.
2. **Search the library index.** Keywords, capability, purpose. If a tool fits, use it as it is.
3. **Search free open-source sources.** Only when the library has no hit.
4. **Build the gap.** Only when nothing fits. The exact need is named and only the missing piece is written.
5. **Gate the tool.** `ruff`, `bandit`, then the isolated test. A tool that fails any gate is not promoted.
6. **Log the attempt.** One JSON object per line in `logs/attempts.jsonl`.
7. **Promote and run.** A tool that passed every gate enters the library. A tool that did not is never promoted.

## Routes and the replanner

A **route** is one concrete way to reach the acceptance criterion. ARM plans the first route, runs it, and when it fails it replans onto a materially different one instead of repeating the same attempt. A route is not a retry.

| route | what it is |
| --- | --- |
| `library` | a tool already in the library |
| `external` | a ready tool from the free external sources (skipped while no adapter is wired) |
| `build` | the provider writes the tool, with one repair and one stronger-model attempt inside this route |
| `different-method` | a fresh build that must not repeat the approach that failed |
| `split` | the same goal on smaller pieces of the input, the outputs joined in order and compared with the whole expected output |
| `reduced` | the smallest useful piece, labelled below what was asked |

The first route is the library when it has a hit, then the external sources when an adapter is wired, otherwise `build`. Each failure moves to the next route that applies, and **at most 3 changes** are allowed (`MAX_ROUTE_CHANGES`), so a task cannot loop. A route that does not apply is logged as skipped with the reason, not as a failed route.

Every route is logged when it starts (`route_start`) and when it ends (`route_end`) with its id, its kind, its plan, the tool or method it used, its gate results, its duration, its model calls and the reason it was abandoned. `python -m arm report` prints the routes of every task; `python -m arm report <task-id>` prints one; `--json` gives the same as JSON.

Nothing is promoted from a failed route, and a reduced output is never presented as the requested result. When the cap is reached the task comes back `incomplete` with `runs/<task>/gap-report.md`, naming every route, why each failed, and the failing gate output.

## Layout

```
arm/                    the harness
  task.py               task file and acceptance criteria, with validation
  library.py            manifest index: load, search, promote, record reuse
  sources.py            free source search (interface plus stub in this version)
  gates.py              promotion gates: ruff, bandit, isolated test
  sandbox.py            isolated test runner
  runner.py             plan -> lookup -> search -> build -> gates -> ladder -> log -> promote -> run
  cli.py                python -m arm
  providers/            the provider interface, dry-run, gemini and opencode
    toolcode.py         the shared check every provider's answer must pass
    seed_tools/         the implementation the dry-run provider returns for the seed gap
library/
  manifest.json         the index ARM searches first
  tools/                promoted tools, one file each
tasks/                  task files with acceptance criteria
fixtures/               known inputs and known expected outputs
logs/                   attempts.jsonl, one line per attempt
runs/                   task output, candidates and gap reports, written at run time
tests/                  the test suite
requirements-dev.txt    the gate tools, installed at run time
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

## The promotion gates

A built tool is promoted only when all three pass, in this order:

1. **`ruff check` and `ruff format --check`** — lint and formatting.
2. **`bandit -q`** — security findings: `exec`, `subprocess`, shell use, hard-coded secrets, file writes.
3. **the isolated test** — its own process, a scratch directory, an environment of `PATH`, `LANG`, `PYTHONIOENCODING`, `HOME`, `TMPDIR` and nothing else, a network namespace when `unshare -n` is available, a blocked `socket` module in every case, a timeout, and the expected output compared byte for byte.

Every gate runs even when an earlier one failed, so a repair gets the whole picture. A single failure is a failed promotion: there is no partial pass, and the model's own claim that its code is fine is not a gate result. When a gate tool is not installed the gate fails closed with that reason instead of passing, so a machine without `ruff` and `bandit` cannot promote anything.

`mypy` and coverage are not wired as gates; they are optional and would make promotion depend on what happens to be installed.

## Model provider

`arm/providers/base.py` defines the interface: `plan(task)` and `build(need, acceptance)`, plus the optional `repair`, `escalate` and `reduce` rungs of the ladder.

`arm/providers/dry_run.py` implements it deterministically. It answers `plan` from the task itself and `build` from a small registry of seed implementations in `arm/providers/seed_tools/`. It makes no network call, needs no key and costs nothing, which is why the whole harness runs and its tests pass offline.

Two real providers exist, and they do the same job in different ways:

- `arm/providers/opencode.py` — OpenCode writes the tool. It is the code-writing layer; ARM keeps the plan, the acceptance criterion, the library, the gates and the promotion.
- `arm/providers/gemini.py` — the model is asked directly for the source of one tool.

Both hand their answer to `arm/providers/toolcode.py`, which refuses anything that is not a plain file name holding Python that parses with `ast` and defines a top-level `run(text, params)`. A rejected answer is a failed build: it is never written as a candidate and never reaches the sandbox. `plan` makes no model call in either provider.

```bash
python -m arm --provider opencode run tasks/001-dedupe-supplier-emails.task.json
python -m arm --provider gemini   run tasks/001-dedupe-supplier-emails.task.json
```

### OpenCode as the code-writing layer

Verified from the project itself on 2026-12-30, not from a blog:

- repository: https://github.com/anomalyco/opencode (`sst/opencode` now redirects there)
- licence: MIT, from the repository's own `LICENSE` file
- headless: `opencode run "..."` is documented for scripts and CI; `--standalone`, `--auto`, `--archived`, `--format json` and `-m <provider>/<model>` are real flags of `opencode run` in v2.7.0
- free provider: `opencode models` lists its own free models (`deepseek-v4.1-flash-free`, `flint-v1.1-free`, `mimo-v2.6-flash-free` and others). A run on `opencode/deepseek-v4.1-flash-free` completed with no account and no key, wrote the requested file, and reported `cost: 0`

How ARM calls it, once per rung:

```bash
opencode run --standalone --auto --archived --format json -m opencode/deepseek-v4.1-flash-free "<prompt>"
```

in a throwaway directory holding a config that denies `bash`, `webfetch` and writes outside the directory, and allows editing inside it. The prompt asks for exactly one file, `tool.py`. ARM reads that file, refuses a run that wrote none or several, and validates the source as above. The directory is deleted afterwards; nothing OpenCode writes reaches the repository.

Settings: `ARM_OPENCODE_MODEL` (default `opencode/deepseek-v4.1-flash-free`), `ARM_OPENCODE_STRONG_MODEL` (default `opencode/big-pickle`), `ARM_OPENCODE_MAX_CALLS` (default 4), `ARM_OPENCODE_TIMEOUT` seconds (default 240), `ARM_OPENCODE_BIN` if the binary is not on `PATH`.

The environment is passed through unchanged, so a key the caller exported reaches OpenCode the way its own docs describe. The default free models need no key. Pointing OpenCode at Gemini needs a Google model selected in OpenCode's own configuration; that is OpenCode's own sign-in, not something ARM sets up.

The binary is installed at run time (`npm i -g @opencode/cli@2.7.0`) and is large: about 1.1 GB unpacked, because npm pulls one binary per platform. The workflow installs it in its own job so the test matrix does not pay for it, and every test that needs it skips when it is absent.

### Which Gemini model

Google retires models per key: on 2026-12-30 the API answered `models/gemini-2.5-flash is no longer available to new users` and pointed at `gemini-3.5-flash-lite`, which is the default here. Both models are settings, so a retirement is an environment change, not a code change.

### The Gemini key

The key is read from the environment variable `GEMINI_API_KEY`. It is sent in the `x-goog-api-key` header, never in a URL, and it is never written to the repository, a task file, a fixture, a log line or an error message. Nothing in this repository contains a key, and nothing should: a task file or a fixture holding one would leak it into every log that quotes them.

### The call cap

A single task may make **6 model calls** by default (`ARM_GEMINI_MAX_CALLS`, `ARM_OPENCODE_MAX_CALLS`): the build route's build, repair and stronger-model attempt, then the different-method, split and reduced routes. For Gemini every HTTP attempt counts, retries included. For OpenCode one non-interactive run counts as one call, even though OpenCode may take several model steps inside it. When the cap is reached the provider refuses to go further and says so; the ladder records that rung as failed and carries on with what it has.

Other Gemini settings: `ARM_GEMINI_MODEL` (default `gemini-3.5-flash-lite`), `ARM_GEMINI_STRONG_MODEL` (default `gemini-3.5-flash`), `ARM_GEMINI_TIMEOUT` seconds (default 90, enough for a thinking model on the stronger rung), `ARM_GEMINI_BACKOFF` seconds (default 1.0).

### Retry

A Gemini request is retried only on 429 and 5xx, with exponential backoff (1s, 2s by default). Any other refusal — 400, 403, a blocked prompt, a body without text — fails at once with the API's own reason, without retrying. A network failure is reported, not retried. An OpenCode run that exits non-zero is a failed rung with its output attached, and the ladder moves on.

## Run the example

```bash
python -m pip install -r requirements-dev.txt   # ruff and bandit, for the gates
python -m arm run tasks/001-dedupe-supplier-emails.task.json
python -m arm run tasks/002-dedupe-visited-urls.task.json
python -m arm report
python -m arm library
```

Or both tasks in order:

```bash
python -m arm run-all tasks
```

The first task finds no tool in the empty library, finds nothing in free sources, builds `dedupe_lines`, gates it, promotes it and runs it. The second task is a different job with different inputs, and it uses the same tool with different parameters (`ignore_case: false`, `keep: "last"`) without building anything:

```
task 001-dedupe-supplier-emails
  provider:  dry-run
  tool:      dedupe_lines (built)
  label:     complete
  isolation: process,scrubbed-env,socket-block
  output:    runs/001-dedupe-supplier-emails/suppliers.unique.txt

task 002-dedupe-visited-urls
  provider:  dry-run
  tool:      dedupe_lines (library)
  label:     complete
  isolation: process,scrubbed-env,socket-block
  output:    runs/002-dedupe-visited-urls/visited_urls.unique.txt
```

`logs/attempts.jsonl` shows the order: `plan`, `library_lookup`, `source_search`, `route_start`, `build`, `gates`, `test`, `promote`, `route_end`, `run` for the first task; `route_start`, `test`, `reuse`, `route_end`, `run` for the second. No `build` line appears twice.

When a route fails the log carries the reason on its `route_end` record, then the next `route_start`, its `gates`, `test` and so on, and finally `gap_report` if nothing passed. `runs/<task>/candidate/attempt-<n>/` keeps every version of the tool that was gated, so the failures stay inspectable.

```
task 003-strip-trailing-whitespace: 4 route(s)
  route-1 build            abandoned 12.4s 3 call(s) tool: trim_trailing
      plan: the provider writes the tool for the gap (one repair and one stronger model inside)
      why:  failed gates: test
  route-2 different-method abandoned 3.1s 1 call(s) tool: strip_lines
      ...
  (skipped external: no source adapter is wired)
```

## Tests

```bash
python -m unittest discover -s tests -v
```

The suite covers the task spec refusing work without acceptance criteria, the library index and its search, the sandbox refusing a mismatch, a network attempt, a timeout and a missing file, the environment scrub, the dry-run provider making no socket call, the full seed loop, reuse without rebuilding, the `python -m arm` entry point, the gate order and the partial-pass refusal, the gemini answer parsing, the call cap and the retry rules, and the replanner: the route order, a repair staying inside the build route, a change to a different method, the change cap, the skipped routes, the route record fields, the reduced route, and the report grouping routes by task.

The provider tests are fixture-based: a fake transport returns canned API bodies and a fake runner stands in for the OpenCode binary, so they need no network, no key and no binary. The one real-model test skips unless `GEMINI_API_KEY` is set, and the one live OpenCode test skips unless the binary is present and `ARM_OPENCODE_LIVE` is set. The tests that need the real `ruff` and `bandit` skip when they are not installed; the promotion path itself does not skip.

## Not built in this version

- A real free source search. `arm/sources.py` is an interface and a stub that reports it found nothing, rather than pretending it looked.
- `mypy` and coverage as gates.
- An external source adapter: the `external` route is planned, logged as skipped, and never used.
- An OpenCode run counted per model step; one run counts as one call.
- Parallel tasks, retries of a whole task and tool versioning.
- Any storage beyond the JSON manifest and the JSONL log.

## Requirements

Python 3.10 or newer. The harness itself is standard library only. The promotion gates need `ruff` and `bandit` installed at run time (`requirements-dev.txt`); without them nothing is promoted. The OpenCode provider needs the `opencode` binary (`npm i -g @opencode/cli@2.7.0`, about 1.1 GB unpacked); the dry-run and gemini providers do not. No paid service, no key for the dry-run path, no model download.

## Licence

No licence is granted yet: the repository has no `LICENSE` file, so the default applies.
