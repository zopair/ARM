"""Shared data types, transport, normalisation and status helpers for sources.

These pieces are independent of any one vendor API. Keeping them in one small
module lets each source adapter in ``arm.source_adapters`` depend on the same
transport and result shape without importing its siblings.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

DEFAULT_LIMIT = 5
DEFAULT_TIMEOUT = 8.0
PYPI_LOOKUPS = 3
USER_AGENT = "ARM-source-search/0.2 (+https://github.com/zopair/ARM)"

RESULT_KEYS = ("name", "url", "description", "licence", "source")

LIMITS = {
    "github": "repository and code search: 10 requests a minute without a token, "
              "30 with one; code search refuses an anonymous caller (HTTP 401)",
    "pypi": "no published rate limit; ARM makes at most "
            f"{PYPI_LOOKUPS} exact-name lookups per search, because PyPI has no "
            "keyword search API",
    "huggingface": "no published rate limit; one model request and one dataset "
                   "request per search, and HTTP 429 is reported as rate limited",
}

STOPWORDS = {
    "a", "an", "and", "the", "of", "to", "from", "in", "for", "with", "on",
    "text", "lines", "line", "list", "file", "files", "data",
}


class SourceUnreachable(RuntimeError):
    """The source could not be reached at all: DNS, connection, TLS or a timeout."""


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes

    def json(self):
        if not self.body:
            return None
        try:
            return json.loads(self.body.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            return None


def _lower(headers) -> dict:
    return {str(key).lower(): value for key, value in dict(headers or {}).items()}


def _reason(exc: Exception) -> str:
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return "timed out"
    return str(reason) or exc.__class__.__name__


class HttpTransport:
    """The only place in ARM that touches the network.

    Tests pass a recorded transport instead, so the suite never opens a socket.
    An HTTP error is returned as a Response so the caller can read its status
    and headers; only a failure to reach the host at all raises.
    """

    def get(self, url, timeout=DEFAULT_TIMEOUT, headers=None) -> Response:
        request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        request_headers.update(headers or {})
        request = urllib.request.Request(url, headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return Response(response.status, _lower(response.headers), response.read())
        except urllib.error.HTTPError as exc:
            return Response(exc.code, _lower(exc.headers), exc.read())
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            raise SourceUnreachable(_reason(exc)) from exc


# -- small helpers ------------------------------------------------------------

def one_line(text, limit=200) -> str:
    """Collapse a description to one line, and cut it at a word boundary."""
    line = " ".join(str(text or "").split())
    if len(line) <= limit:
        return line
    cut = line[:limit].rsplit(" ", 1)[0]
    return cut + "..."


def terms(need: dict, max_terms: int = 3) -> list:
    """The words to search for, most specific first: the need's own keywords."""
    words = []
    for word in list(need.get("keywords") or []) + str(need.get("capability", "")).split():
        word = str(word).strip().lower()
        if len(word) > 1 and word not in STOPWORDS and word not in words:
            words.append(word)
    return words[:max_terms]


def query_for(need: dict) -> str:
    """The query sent to GitHub and Hugging Face.

    Their search APIs AND the terms they are given, so ARM sends the single most
    specific word of the need rather than a phrase that matches nothing.
    """
    found = terms(need)
    if found:
        return found[0]
    return one_line(need.get("capability", ""), 60)


def result(name, url, description, licence, source) -> dict:
    return {
        "name": one_line(name, 120),
        "url": url,
        "description": one_line(description),
        "licence": licence or None,
        "source": source,
    }


def status(name, state, count=0, reason="", **extra) -> dict:
    entry = {"source": name, "status": state, "results": count, "reason": reason}
    entry.update(extra)
    return entry


def _iso(epoch) -> str | None:
    try:
        return datetime.fromtimestamp(int(epoch), timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return None


def rate_limit(response: Response) -> dict | None:
    """Read a quota stop out of a 403 or 429. None means it is not a quota stop."""
    if response.status not in (403, 429):
        return None
    headers = response.headers
    remaining = headers.get("x-ratelimit-remaining")
    retry_after = headers.get("retry-after")
    if response.status == 403 and remaining not in (None, "0") and not retry_after:
        return None  # a plain refusal, not an exhausted quota
    info = {"retry_after_seconds": None, "reset_at": _iso(headers.get("x-ratelimit-reset"))}
    if retry_after is not None:
        try:
            info["retry_after_seconds"] = max(0, int(str(retry_after).strip()))
        except ValueError:
            info["retry_after_seconds"] = None
    elif info["reset_at"]:
        try:
            reset = int(headers.get("x-ratelimit-reset"))
            info["retry_after_seconds"] = max(0, reset - int(datetime.now(timezone.utc).timestamp()))
        except (TypeError, ValueError):
            info["retry_after_seconds"] = None
    return info


# -- base source ---------------------------------------------------------------

class Source:
    """One free source. search() returns (results, status) and never raises."""

    name = "source"

    def __init__(self, transport=None, limit=DEFAULT_LIMIT, timeout=DEFAULT_TIMEOUT):
        self.transport = transport or HttpTransport()
        self.limit = max(1, int(limit))
        self.timeout = timeout

    def search(self, need: dict):
        raise NotImplementedError

    def describe(self) -> dict:
        return {"source": self.name, "limit": LIMITS.get(self.name, ""), "results_per_search": self.limit}


def offline_requested() -> bool:
    return str(os.environ.get("ARM_OFFLINE", "")).strip().lower() in ("1", "true", "yes")


def summarise(states: dict, results: list) -> str:
    answered = [name for name, state in states.items() if state["status"] in ("ok", "empty")]
    if not answered:
        return "no source answered: " + "; ".join(
            f"{name} {state['status']}" for name, state in states.items())
    line = f"{len(results)} result(s) from " + ", ".join(answered)
    trouble = [f"{name} {state['status']}" for name, state in states.items()
               if state["status"] not in ("ok", "empty")]
    if trouble:
        line += "; no results from " + ", ".join(trouble)
    return line
