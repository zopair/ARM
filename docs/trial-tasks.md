# Trial tasks

Ten task files that will fill the tool library once a real model provider is wired in. Each one is a job that came out of real work: a supplier directory page, a supplier statement, the Arabic attendance workbook, a client's website list, the operating contract, the November payroll run, lead posts, an invoice total, and a raw sheet that has to be checked before it goes out.

They are not run yet. `arm/providers/dry_run.py` has a seed implementation only for `dedupe lines of text`, so any of these would stop at the build step with "the dry-run provider has no seed implementation". That is why they live in `tasks/trials/` and not in `tasks/`: the CI step `python -m arm run-all tasks` runs every `*.task.json` directly under `tasks/`, and it must stay green while the provider is missing. Nothing in the harness changed to make room for them.

| Task | Capability it exercises | Acceptance criterion |
| --- | --- | --- |
| [003](../tasks/trials/003-collect-supplier-records-from-directory.task.json) | Extract a table from a saved HTML page | `suppliers.csv` holds the header `name,city,activity,website,phone` and exactly six rows in page order, with entities decoded, whitespace collapsed, empty cells kept as empty fields, and only comma-bearing fields quoted |
| [004](../tasks/trials/004-extract-transactions-from-statement-pdf.task.json) | Extract a table from a text PDF statement | `transactions.csv` holds exactly six transactions, debits positive and credits negative to two decimals, the wrapped pallet-wrap description joined, and the opening balance, totals and footer left out |
| [005](../tasks/trials/005-arabic-attendance-report.task.json) | Format an Arabic spreadsheet export into a report | `attendance-report.txt` reproduces the printed report byte for byte: Arabic-Indic digits read as ASCII, five columns padded to widths 20/5/7/10/10, each total hours × rate ÷ 8 rounded half up, and a total line summing them |
| [006](../tasks/trials/006-url-reachability-report.task.json) | Classify URLs from a probe log into a reachability report | `reachability.csv` holds seven rows, one per address after normalisation, each classified reachable, redirected, broken or unreachable, ordered broken first, with the redirect target kept exactly |
| [007](../tasks/trials/007-diff-two-contract-versions.task.json) | Unified diff of two versions of a text file | `contract.diff` holds the `---`/`+++` headers and exactly two hunks with three lines of context, one changing article 2 and one inserting article 12, and no false change for the lines that only moved |
| [008](../tasks/trials/008-merge-payroll-sheets.task.json) | Merge several spreadsheets into one report | `payroll-statement.csv` holds one row per employee id across all three sheets, outer-joined, with gross hours × rate ÷ 8, net gross minus advances, and four rows sorted by id |
| [009](../tasks/trials/009-normalise-lead-phone-numbers.task.json) | Normalise phone numbers to E.164 | `phone-numbers.csv` holds ten rows, every derivable number as `+20` plus ten digits, with `ok`, `duplicate` or `invalid` per row and an empty `e164` only where no form could be derived |
| [010](../tasks/trials/010-work-request-fields.task.json) | Extract structured fields from a work request post | `work-requests.csv` holds three rows with the budget next to جنيه or EGP, the deadline in days, the skill words in the order they appear, and the first email or phone, empty where the post gives none |
| [011](../tasks/trials/011-amount-in-arabic-words.task.json) | Write an amount in Arabic words | `amounts-in-words.txt` holds four lines of `<amount>TAB<words>`, each ending in فقط, with the جنيه / جنيهًا and قرش / قرشًا choice following the last two digits |
| [012](../tasks/trials/012-attendance-validation.task.json) | Validate spreadsheet rows against a ruleset | `violations.csv` holds exactly eight problems, sorted by row then field, covering an empty name, an empty national id, hours out of range, a date outside the month, a date in the wrong shape, a short national id and one duplicate pair reported on its later row only |

## What the ten cover

Parsing three shapes of input (HTML table, PDF text layer, CSV), normalising and joining (phone numbers, three sheets), computing (payroll gross and net, Arabic words), comparing (unified diff), classifying (URL reachability) and checking (ruleset violations). No two tasks share a capability string, which is what the library search keys on, so a tool built for one will not be mistaken for a tool for another.

## Fixtures

Every task has a known input and a known expected output under `fixtures/trials/<task id>/`, small enough to read in the repository:

```
fixtures/trials/003-directory-to-table/          directory.html, directory.expected.csv
fixtures/trials/004-statement-table-from-pdf/    statement.pdf, statement.txt, transactions.expected.csv
fixtures/trials/005-arabic-attendance-report/    attendance-export.csv, report.expected.txt
fixtures/trials/006-url-reachability/            urls-and-probes.txt, reachability.expected.csv
fixtures/trials/007-contract-diff/               contract-two-versions.txt, contract.expected.diff
fixtures/trials/008-payroll-merge/               three-sheets.txt, statement.expected.csv
fixtures/trials/009-phone-numbers/               numbers.txt, numbers.expected.csv
fixtures/trials/010-work-request-fields/         posts.txt, posts.expected.csv
fixtures/trials/011-amount-in-arabic-words/      amounts.txt, amounts.expected.txt
fixtures/trials/012-attendance-validation/       attendance-raw.csv, violations.expected.csv
```

The rows are sample data, not client data. The names, suppliers and numbers are invented for the fixtures.

## Two fixtures that carry a conversion the harness does not do

The harness reads a task's input with `read_text` and compares the tool's output byte for byte, so a task's input is one text file and its output is one text file. Two of these tasks need a step before that point:

- **004** is a real PDF, `statement.pdf`, kept beside its text layer. `statement.txt` is what `pdftotext -layout` produces from it, and that text layer is what the task feeds the tool. Extracting the layer is a standard tool's job, not a step ARM should build.
- **006** checks reachability, and the sandbox blocks every socket, so a tool cannot probe a site from inside an isolated test. `urls-and-probes.txt` carries the probe log recorded from the address list, and the task tests the part that has to be right every time: normalisation, de-duplication, joining and classification. If the sandbox ever gains a network allowance for named tools, this task can take the raw list alone and do the probing itself.

Both are stated here rather than hidden in the fixtures, because a task whose input is not what its command names would be a lie in the acceptance criteria.

## Running them later

When a real provider is wired in:

```bash
python -m arm run-all tasks/trials
```

Each task that finds nothing in the library builds its tool, tests it against the expected output in isolation, and promotes it only on a byte-for-byte match. The library index ends up with ten entries, one per capability above.

Every run writes an attempt record: the task type, the capability, the acceptance criteria and their result, the tool and its source, the duration, the model calls, the gates, the attempt number and, on a failure, the blocker, its cause and the remedy. `python -m arm report` prints one table over all twelve tasks and writes it to `reports/attempts.md`; until the provider is wired, the ten below show `not run yet`. The record format is documented in the README.
