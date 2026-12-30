# ARM

ARM is an execution arm. You give it a command. It states what success looks like before it starts, looks for a tool it already has, searches free sources when its library has nothing, builds only the missing piece, tests that piece in isolation, logs the attempt, and keeps the tool in its own library so the next task does not repeat the work.

It is not a chat agent and it does not make decisions for anyone. It takes a task file, runs it, and leaves evidence behind.

## Order of work

1. **State the acceptance criteria first.** The input, the exact output, and the conditions for success. A task file without them is refused.
2. **Search the library index.** Keywords, capability, purpose. If a tool fits, use it as it is.
3. **Search free open-source sources.** Only when the library has no hit.
4. **Build the gap.** Only when nothing fits. The exact need is named, the analogue it mimics is named, and only the missing piece is written.
5. **Gate the tool.** `ruff`, `bandit`, then the isolated test. A tool that fails any gate is not promoted.
6. **Log the attempt.** One JSON object per line in `logs/attempts.jsonl`.
7. **Promote and run.** A tool that passed every gate enters the library. A tool that did not is never promoted.

When a route fails, ARM replans onto a materially different one instead of repeating the attempt: see [Routes and the replanner](#routes-and-the-replanner).

## Layout

```
arm/                    the harness
  task.py               task file and acceptance criteria, with validation
  library.py            manifest index: load, search, promote, record reuse
  sources.py            free source search: GitHub, PyPI, Hugging Face, with a status per source
  sandbox.py            isolated test runner
  gates.py              the promotion gates: ruff, bandit, the isolation test, enforced
  report.py             one table over every task, from the attempt log
  runner.py             plan -> lookup -> search -> routes -> gates -> log -> promote -> run
  cli.py                python -m arm
  providers/            the provider interface: dry-run, gemini and opencode
    toolcode.py         the check every provider's answer passes, and the brief they get
    seed_tools/         the implementation the dry-run provider returns for the seed gap
library/
  manifest.json         the index ARM searches first
  tools/                promoted tools, one file each
tasks/                  task files with acceptance criteria
  trials/               ten trial tasks, kept out of the CI run
fixtures/               known inputs and known expected outputs
logs/                   attempts.jsonl, one line per attempt (tracked evidence)
reports/                attempts.md, the table written by `python -m arm report` (tracked evidence)
runs/                   task output, written at run time (per-run scratch, not tracked)
tests/                  the test suite
requirements-dev.txt    the gate tools (ruff, bandit), installed at run time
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

## The promotion gates

A built tool is promoted only when all three pass, in this order:

1. **`ruff check` and `ruff format --check`** — lint and formatting.
2. **`bandit -q`** — security findings: `exec`, `subprocess`, shell use, hard-coded secrets, file writes.
3. **the isolated test** — the process, environment, network block and byte-for-byte comparison above.

Every gate runs even when an earlier one failed, so a repair gets the whole picture. A single failure is a failed promotion: there is no partial pass, and the model's own claim that its code is fine is not a gate result. When a gate tool is not installed the gate fails closed with that reason instead of passing, so a machine without `ruff` and `bandit` cannot promote anything. Install them with `python -m pip install -r requirements-dev.txt`.

Lint reads a copy of the tool written `0644` in a scratch directory: ARM writes tools as data, never as executables, so the file's own mode is not part of what is judged.

## Model provider

`arm/providers/base.py` defines the interface: `plan(task)` and `build(need, acceptance)`, plus the optional `repair`, `escalate`, `rebuild` and `reduce` calls the replanner uses.

`arm/providers/dry_run.py` implements it deterministically. It answers `plan` from the task itself and `build` from a small registry of seed implementations in `arm/providers/seed_tools/`. It makes no network call, needs no key and costs nothing, which is why the whole harness runs and its tests pass offline.

Two real providers exist and do the same job in different ways:

- `arm/providers/opencode.py` — OpenCode writes the tool. It is the code-writing layer; ARM keeps the plan, the acceptance criterion, the library, the gates and the promotion.
- `arm/providers/gemini.py` — the model is asked directly for the source of one tool.

A third provider is a list rather than a single vendor: `arm/providers/registry_provider.py` asks the registry below which free provider to use, calls it through its adapter, and moves to the next one when a provider says its quota is spent or its key is refused. It is `--provider registry`.

All of them hand their answer to `arm/providers/toolcode.py`, which refuses anything that is not a plain file name holding Python that parses with `ast` and defines a top-level `run(text, params)`. A rejected answer is a failed build: it is never written as a candidate and never reaches the sandbox.

```bash
python -m arm --provider opencode run tasks/001-dedupe-supplier-emails.task.json
python -m arm --provider gemini   run tasks/001-dedupe-supplier-emails.task.json
```

### OpenCode as the code-writing layer

Verified from the project itself on 2026-12-30: repository https://github.com/anomalyco/opencode (`sst/opencode` redirects there), MIT licence from its own `LICENSE`, headless `opencode run` documented for scripts and CI, and its own free models (`opencode models`) usable with no account and no key. ARM calls it once per rung as

```bash
opencode run --standalone --auto --archived --format json -m opencode/deepseek-v4.1-flash-free "<prompt>"
```

in a throwaway directory whose config denies `bash`, `webfetch` and writes outside it, and asks for exactly one file, `tool.py`. A run that wrote none or several is refused. The binary is installed at run time (`npm i -g @opencode/cli@2.7.0`) and is large, about 1.1 GB unpacked.

Settings: `ARM_OPENCODE_MODEL`, `ARM_OPENCODE_STRONG_MODEL`, `ARM_OPENCODE_MAX_CALLS`, `ARM_OPENCODE_TIMEOUT`, `ARM_OPENCODE_BIN`.

### The Gemini key

The key is read from `GEMINI_API_KEY`, sent in the `x-goog-api-key` header, never in a URL, and never written to the repository, a task file, a fixture, a log line or an error message. Google retires models per key: on 2026-12-30 the API answered that `gemini-2.5-flash` is no longer available to new users, so the default is `gemini-3.5-flash-lite` (`ARM_GEMINI_MODEL`), with `gemini-3.5-flash` as the stronger rung (`ARM_GEMINI_STRONG_MODEL`).

### The call cap

A single task may make 6 model calls by default (`ARM_GEMINI_MAX_CALLS`, `ARM_OPENCODE_MAX_CALLS`): build, repair, stronger model, different method, split, reduced. Every HTTP attempt counts, retries included; for OpenCode one run counts as one call. One call is held back for the reduced route, so a retry cannot spend the slot the route that still delivers something needs. When the cap is reached the provider refuses to go further and says so; the replanner records that route as abandoned and carries on.

### Retry

A Gemini request is retried only on 429 and 5xx, with exponential backoff (1s, 2s). Any other refusal — 400, 403, a blocked prompt, a body without text — fails at once with the API's own reason. An OpenCode run that exits non-zero is a failed route with its output attached.

## The provider registry

Free providers differ in endpoint shape, in how the key travels, and in what "free" means. `arm/providers/registry.py` holds that as plain data, one entry per provider; `arm/providers/adapters.py` turns an entry into an HTTP call; `arm/providers/rotation.py` chooses between them; `arm/providers/registry_provider.py` gives the whole thing the same provider interface as Gemini and OpenCode.

```bash
python -m arm providers            # what the rotation sees now: used / capacity per provider
python -m arm providers --json     # the same rows, plus the providers that were dropped
python -m arm --provider registry run tasks/003-collect-supplier-records-from-directory.task.json
```

### What is in it, and where the numbers came from

Every capacity below was read from the provider's own page on the date in the table, not from memory or a blog. `arm/providers/registry.py` carries the URL and the date next to each number.

| Provider | Route | Model ARM uses | Free capacity | Read from |
| --- | --- | --- | --- | --- |
| Groq | own API | `openai/gpt-oss-120b` | 10 requests a minute, 100 a day, 8K tokens a minute, 200K a day | https://console.groq.com/docs/rate-limits |
| Qwen, through Groq | aggregator | `qwen/qwen3.8-27b` | the same Groq allowance, on a separate model | https://console.groq.com/docs/rate-limits |
| Cohere | own API | `command-a-03-2025` | trial keys: 1,000 API calls a month, 20 a minute | https://docs.cohere.com/docs/rate-limits |
| Cloudflare Workers AI | own API | `@cf/openai/gpt-oss-120b` | Workers Free: 10,000 Neurons a day, reset 00:00 UTC | https://developers.cloudflare.com/workers-ai/platform/pricing/ |
| Google Gemini | own API | `gemini-3.5-flash-lite` | free tier per project, per minute and per day, reset midnight Pacific | https://ai.google.dev/gemini-api/docs/rate-limits |
| OpenRouter | own API | a `:free` model | free-model caps in `X-Ratelimit-*` headers | https://openrouter.ai/docs/api-reference/limits |

All read on 2026-12-30.

Two kinds of capacity are marked honestly. A provider that publishes a number of requests per window has `capacity: {"limit": n, "window": "day"|"month"}` and is counted. A provider whose free allowance is not a request count (Cloudflare's Neurons, Gemini's per-project dashboard, OpenRouter's headers) has `capacity: None`, is not counted, and is a last resort: the rotation uses it only when nothing counted is available, and the reason it writes down says so.

Not in the registry, with the reason:

| Provider | Why not |
| --- | --- |
| Cerebras | its free trial needs a verified payment method and is $5 of credits that expire after 30 days; its own docs say there is no permanently free tier |
| SambaNova Cloud | its Free plan says to add a payment method and purchase credits to run the first request |
| Z.ai (GLM) | its pricing page prices the flash family; no free API tier is listed |
| Kimi | the Cloudflare route needs paid billing; no other free route was verified |
| DeepSeek | its own API is paid, and no free aggregator route was verified |
| Perplexity | no free API tier |
| Manus, Lovable | products, not model APIs |

### The rotation

Each call is a request for room: the provider with the lowest used / capacity ratio for the current window wins, equal ratios go to the stronger model, a provider that has reached its limit stays out until its window resets, and a provider that refused the key stays out for the rest of the run. An uncounted provider is used only when no counted one is left. The choice is deterministic, so the same log always produces the same sequence.

Counting is by budget, not by entry. groq and groq-qwen are two models behind one Groq key and one published allowance, so both entries carry `budget: "groq"` and together spend 100 requests a day, not 100 each.

A 429 is two different things, and the rotation tells them apart. A short `Retry-After` is a burst: the provider is set aside for that wait (`provider_cooldown`, capped at five minutes) and comes back in the same run. An explicit limit message ("requests per day", "quota", "credit"), or a reset header with no short retry, is the window's allowance spent: `provider_exhausted` until the reset. A 429 that says neither is read as the window being spent, because nothing in it says when the provider comes back.

Every switch is written down. A provider whose 429 was a burst is recorded as `provider_cooldown` with the seconds and the time it comes back, one whose allowance is spent as `provider_exhausted` with the reset time; every successful call is a `provider_use` record with the provider, its budget, the model, the ratio it was chosen on and the reason, plus the providers dropped on the way in a `switches` list on the next entry. The counters live in the attempt log, so the next task reads them from there and a report can be reproduced from the log alone.

```bash
grep provider_use logs/003-*/attempts.jsonl
```

The call cap is unchanged and holds across providers: 6 calls per task by default, one of them reserved for the reduced route, so a retry on one provider cannot spend the slot a different provider needs for the reduced route.

### Adding an adapter

An adapter is one function with this signature:

```python
def my_vendor(spec, *, prompt, model, key, timeout=60, transport=None) -> Completion
```

It builds the endpoint from `spec["endpoint"]` and `model`, sets the auth header from `spec["auth"]`, sends one request through `transport` (a callable `(url, headers, payload, timeout) -> (status, body)`; `urllib_transport` is the default and the tests pass a fake), and returns a `Completion` with the text and the token counts when the provider reports them. It does no retrying and makes no judgement about the answer; `toolcode.parse_answer` does that.

Failures are typed, so the rotation can tell them apart without reading prose: `RateLimited` (a 429 with a short retry: a cooldown, not a spent window), `QuotaExhausted` (an explicit limit message, a reset header with no short retry, or a 429 that says nothing), `AuthFailed` (401/403 or a key the provider rejects), `RequestTimeout`, `BadResponse` (unreadable body, no text, or a truncated answer), `ProviderConfiguration` (an endpoint template whose placeholder has no value in the provider's config or the environment), and `ProviderError_` for anything else.

An endpoint is a template. `{model}` comes from the call; every other placeholder is filled from the entry's own config or from an environment variable of the same name, which is how Cloudflare's `{CLOUDFLARE_ACCOUNT_ID}` resolves. A placeholder with nothing to fill it is a `ProviderConfiguration`, so the rotation drops that provider and the run carries on with the next one instead of dying on a `KeyError`. A new provider is a new entry in `registry.py` plus a fixture of its response body under `tests/fixtures/providers/`; the tests need no network and no key.

## Experience-based adaptation

ARM carries a small amount of structured evidence from earlier attempts into
later builds of the same capability. Before a new task is built, it reads the
attempt log and retrieves up to five recent, distinct gate failures for an
exact capability match. The provider brief receives the tool identifier and
the failed gate names, so a later attempt has evidence of approaches that
already failed.

Raw gate output is not replayed into provider prompts: it may contain task
data. Successful runs are not treated as failures, and unrelated capabilities
are not mixed into the same lesson set.

This is an initial cross-run adaptation mechanism. It does not yet modify
ARM's own framework code, learn generalized strategies across capabilities,
or prove that successive versions of ARM become more capable. Those require a
separate architecture-evolution loop with candidate isolation, regression
evaluation, and measured comparison before adoption.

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

## Routes and the replanner

A **route** is one concrete way to reach the acceptance criterion. ARM plans the first route, runs it, and when it fails it replans onto a materially different one. A route is not a retry.

| route | what it is |
| --- | --- |
| `library` | a tool already in the library |
| `external` | a ready tool from the free external sources; skipped while adopting a third-party tool is not built |
| `build` | the provider writes the tool, with one repair and one stronger-model attempt inside this route |
| `different-method` | a fresh build that must not repeat the approach that failed |
| `split` | the same goal on smaller pieces of the input, outputs joined and compared with the whole expected output |
| `reduced` | the smallest useful piece, labelled below what was asked |

Each failure moves to the next route that applies, and **at most 3 changes** are allowed (`MAX_ROUTE_CHANGES`), so a task cannot loop. A route that does not apply is logged as `route_skipped` with the reason, not as a failed route.

Every route is logged when it starts (`route_start`) and ends (`route_end`) with its id, kind, plan, the tool or method it used, its gate results, its duration, its model calls and the reason it was abandoned. The `attempt` record carries them too, so the report shows them per task.

Nothing is promoted from a failed route, and a reduced output is never presented as the requested result: it is delivered with `label: "below what was asked"` and the missing part named. When the cap is reached the task comes back `incomplete` with `runs/<task>/gap-report.md`, naming every route, why each failed, and the failing gate output.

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
| `status` | `done`, `incomplete`, or `failed` when the task file itself is broken |
| `blocker` | what stopped the run, or `null` |
| `cause` | the step the run stopped in, or `null` |
| `remedy` | what the harness did about it, or `none` |
| `routes` | every route of the run: id, kind, outcome, the reason it was abandoned and its model calls |

The gates are enforced, not merely recorded: a tool that fails one is not promoted, and the attempt record carries the statuses (`passed`, `failed`, `not installed`, `not run`) so the report can show them. A gate that is not installed fails closed. Install the gates with `python -m pip install -r requirements-dev.txt`.

## Report

```bash
python -m arm report
python -m arm report --out reports/latest.md
```

It prints one table over every task in `tasks/` and `tasks/trials/`, and writes the same table to `reports/attempts.md`, so a number in a report can always be traced back to a line in `logs/attempts.jsonl`. The columns are Task, Type, Capability, Acceptance criterion, Acceptance result, Tool, Source, Duration (ms), Model calls, Gates, Attempts, Routes, Blocker, Cause and Remedy.

A task with no attempt yet shows `not run yet` in every column the log would have filled. A log written before the attempt record existed still reports what its step records support, and says `not recorded` for the rest. A half-written last line is skipped rather than crashing the report.

## Evidence: what is tracked

Evidence lives in the repository, so the paths the README points at are tracked:

| path | what it holds | tracked |
| --- | --- | --- |
| `logs/attempts.jsonl` | one line per attempt: the record every number in the report comes from | yes |
| `reports/attempts.md` | the table `python -m arm report` writes | yes |
| `reports/` (anything else) | whatever else a command writes there, such as `--out reports/latest.md` | yes |
| `library/manifest.json`, `library/tools/` | the promoted tools and the index ARM searches | yes |
| `runs/` | the output of one run, its candidate tools and its gap report | no |

`runs/` is the only one that is not tracked: it is per-run scratch, written while a task runs, and running the task again rebuilds it. Everything else is committed, so a fresh clone holds the evidence the README describes instead of an empty `reports/`.

A fresh clone reproduces the table: `python -m arm report` rebuilds `reports/attempts.md` from `logs/attempts.jsonl` byte for byte, and `tests/test_report.py` fails when the committed table and the committed log disagree, so a stale report cannot stand as evidence.

## Not built in this version

- A provider registry: today there are three providers behind one interface, not a list with an ordered fallback and a per-provider rotation.
- Adopting a ready external tool: the search finds candidates, and the `external` route says so and stands aside, because downloading and running a third-party tool is not built.
- `mypy` and coverage as gates.
- Parallel tasks, retrying a whole task and tool versioning.

## Requirements

Python 3.10 or newer. Standard library only. No paid service, no key, no model download.

## Licence

No licence is granted yet: the repository has no `LICENSE` file, so the default applies.


## Inspecting and evolving ARM itself

ARM can now produce a static, machine-readable model of its own Python architecture:

```bash
python -m arm architecture
python -m arm architecture --json
```

The report at `reports/architecture.json` lists Python modules, statically observed imports, dependency edges, module sizes, and deterministic findings such as import cycles and high fan-out. Findings include proposed remedies. This is a source-derived model, not a complete runtime call graph: dynamic imports and runtime behavior are explicitly outside its current scope.

A candidate change is evaluated in a separate workspace. The source checkout is never edited by candidate creation or evaluation:

```bash
python -m arm candidate-create ../arm-candidate
# Make proposed source changes only inside ../arm-candidate.
python -m arm candidate-evaluate ../arm-candidate --version candidate-001

# A later iteration can start from the last accepted archive:
python -m arm candidate-create ../arm-candidate-002 --from-version candidate-001
# Make the next proposed changes inside ../arm-candidate-002.
python -m arm candidate-evaluate ../arm-candidate-002 --baseline .arm/versions/candidate-001 --version candidate-002
```

Evaluation runs the same unittest regression command against the current checkout and candidate, records both outcomes and durations, and rejects a failing baseline, a failing candidate, or a candidate whose regression suite is more than 10% slower. An accepted candidate is archived under `.arm/versions/<version-id>/`; `.arm/current-version.txt` records the latest accepted archive. The archive is recoverable, but promotion does not overwrite the active checkout or merge a branch.

**Current boundary:** ARM now has architecture inspection, deterministic diagnostic recommendations, isolated candidate workspaces, regression comparison, rejection, and version archives. The provider interface still builds task tools rather than proposing and applying multi-file changes to ARM's own source. Therefore autonomous architectural change generation and recursive self-improvement are not yet established. Candidate edits currently require an external development actor; the next stage is to connect a dedicated architecture-change proposal/apply interface and evaluate it through this candidate gate.


## Autonomous planning and tool creation

The source-evolution worker is not restricted to a developer-authored task or a fixed
tool inventory. Each cycle starts with an evidence-derived seed backlog, then the
agent is instructed to inspect the candidate, revise and expand its own plan, set
priorities and dependencies, and create any local helper tools or source modules
needed to execute that plan. Its self-authored plan is stored at
`development/plan.json` inside the isolated candidate workspace. New reusable
Python tools may be created under `arm/agent_tools/` and must include tests.

The seed backlog is a starting point, not a ceiling. The agent may add, split,
reprioritize, and sequence work as it discovers new requirements. Existing
evaluation, regression, integrity, and promotion controls remain outside the
candidate's authority. This preserves freedom to develop while keeping acceptance
evidence independently checked.

## Accepted versions

An accepted cycle is archived under `.arm/versions/<id>` and recorded in
`reports/versions.json` with a fingerprint of its content: file count and a
SHA-256 over every path and every byte.

```bash
python -m arm versions                    # what is recorded
python -m arm versions --verify           # re-hash every archive against its record
python -m arm versions --restore gen4-2026-12-30 --to /tmp/checkout
```

`--verify` fails when an archived version no longer matches its record.
`--restore` copies a version into a new directory and proves the copy matches,
and refuses a destination that already exists, so a restore cannot overwrite
work that was never accepted. A recorded version is never rewritten.

## What a candidate may change, and what it may not

A candidate runs in its own copy of the tree. Some of that copy is the thing
being measured, and some of it is the work; the difference is fixed in
`arm/self_development.py` and enforced by `validate_candidate_integrity` before
any number is trusted.

Protected, because it is the evaluation itself:

| Path | Why |
| --- | --- |
| `tests/` | the regression suite; a candidate may add a new test file, never change or delete an existing one |
| `fixtures/` | the reference data every measured task is checked against, including `fixtures/trials/` |
| `tasks/*.task.json` | the seed task files the offline benchmark measures |
| `.github/workflows/` | the CI that runs the gates |
| `arm/benchmark.py`, `arm/evolution.py`, `arm/self_development.py`, `arm/import_probe.py`, `arm/versions.py`, `arm/gates.py`, `arm/sandbox.py`, `arm/cli.py` | the evaluator, the measurement, the isolation, the operational probe, the version record |
| `reports/versions.json` | the record of what was accepted, with fingerprints |
| `requirements-dev.txt` | the gate tools |

`arm/architecture.py` is deliberately **not** protected. A candidate may improve
the analyser; what it may not do is decide what its own tree is measured to
contain. The verdict runs the baseline's detector over the candidate tree
(`arm.architecture.reference_architecture`), the detector's own tests are
protected, and the operational probe is run from the baseline copy the same way.

Open, because it is where the work happens: `arm/` source apart from the files
above, `tasks/trials/`, `development/plan.json`, and everything under `runs/`.
Tasks are created, edited and reordered there, and none of it feeds a gate.

A candidate that edits or deletes a protected path is refused before its
benchmark is read, with the path named in the rejection.

## Measured improvement and source self-development

ARM now has an offline acceptance benchmark and a source-evolution route. The benchmark repeatedly runs the repository's runnable seed tasks in clean temporary workspaces, using the deterministic dry-run provider and no network:

```bash
python -m arm benchmark
```

It reports exact task acceptance, tool reuse, model calls, architecture findings, and the median of three independent wall-time trials. This is a small reproducible seed benchmark, not a claim of broad production performance.

With OpenCode installed, ARM can ask a coding model to inspect and change its own source inside a separate candidate checkout:

```bash
python -m arm --provider opencode self-improve ../arm-candidate --version generation-001

# Start the next autonomous cycle from the previously accepted generation:
python -m arm --provider opencode self-improve ../arm-candidate-002 \
  --from-version generation-001 --version generation-002
```

The source-evolution worker receives the static architecture model and baseline benchmark, may make a cohesive multi-file source/test change in the candidate only, and cannot use shell or web-fetch permissions in its OpenCode workspace configuration. ARM then independently runs the full unittest regression suite and repeats the acceptance benchmark.

Promotion requires all of the following:
- The baseline and candidate regression suites both pass.
- The candidate does not materially regress regression-suite duration.
- Every benchmark task passes exactly; no acceptance result may be lost.
- Tool reuse does not regress.
- Architecture penalty does not increase.
- At least one measured improvement exists: lower architecture penalty, higher tool reuse, or at least 10% lower median benchmark duration.

A candidate with no measurable gain is rejected, even if its tests pass. Accepted candidates are archived under `.arm/versions/`; the active source checkout is not overwritten. Evidence is written to `reports/self-improvement-<version>.json`.

**Important evidence boundary:** the source-evolution workflow and provider interface are implemented and CI-tested with a mocked workspace runner. A real OpenCode model-driven evolution cycle has not yet been demonstrated by this repository's CI. Until a real cycle produces a passing candidate and benchmark evidence, ARM must not be described as having proven autonomous recursive self-improvement.
