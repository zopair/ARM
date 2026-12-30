# Recorded source responses

Every file here is one HTTP response in an envelope:

```json
{"recorded_at": "...", "request": "<url>", "note": "...",
 "status": 200, "headers": {"...": "..."}, "body": <parsed JSON>}
```

`tests/test_sources.py` replays them through a recorded transport, so the whole
suite runs with no network. Each file is the real response body from the URL in
`request`, captured 2026-12-30, trimmed where noted to keep the fixture small.

| file | source | what it is |
| --- | --- | --- |
| `github_repositories.json` | GitHub | `GET /search/repositories?q=dedupe+lines`, first 3 items |
| `github_code_search.json` | GitHub | `GET /search/code` with no token: HTTP 401 `Requires authentication` |
| `github_rate_limited.json` | GitHub | **constructed**, see the note in the file: real rate-limit headers with `remaining: 0` plus GitHub's documented error body |
| `pypi_dedupe.json` | PyPI | `GET /pypi/dedupe/json`, `info` only; licence is the full MIT text, which is why ARM falls back to the classifier |
| `pypi_requests.json` | PyPI | `GET /pypi/requests/json`, `info` only; short `license` string |
| `pypi_missing.json` | PyPI | `GET /pypi/this-package-does-not-exist-arm/json`: HTTP 404 |
| `huggingface_models.json` | Hugging Face | `GET /api/models?search=dedupe`, first 3 items |
| `huggingface_datasets.json` | Hugging Face | `GET /api/datasets?search=dedupe`, first 3 items |

Only `github_rate_limited.json` is not a live capture, and it says so. To
refresh a fixture, request its `request` URL and rewrite the envelope.
