"""Search of free, open-source sources outside the library.

Three sources, none of them paid and none of them needing a key:

  github        repository search over the public API; code search as well when
                a token happens to be in the environment
  pypi          the JSON API, one exact package name at a time
  huggingface   model and dataset search

Every hit is normalised to the same shape: name, url, description, licence
(None when the source does not state one) and source. Each source reports its
own status, so one that is rate limited or unreachable is named as such and the
search carries on with the others. A search that did not look says it did not
look: nothing here reports a result it did not receive.
"""

from __future__ import annotations

import json
import os
import re
import socket
import urllib.error
import urllib.parse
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


# -- sources ------------------------------------------------------------------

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


class GitHubSource(Source):
    name = "github"
    REPO_SEARCH = "https://api.github.com/search/repositories"
    CODE_SEARCH = "https://api.github.com/search/code"

    def __init__(self, transport=None, token=None, **kwargs):
        super().__init__(transport=transport, **kwargs)
        if token is None:
            token = os.environ.get("ARM_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
        self.token = token or None

    def _headers(self) -> dict:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def search(self, need: dict):
        query = query_for(need)
        results, state = self._repositories(query)
        code_results, code_state = self._code_search(query, allow=state["status"] in ("ok", "empty"))
        results.extend(code_results)
        state["results"] = len(results)
        state["code_search"] = code_state["status"]
        state["code_search_reason"] = code_state["reason"]
        return results, state

    def _repositories(self, query: str):
        url = (f"{self.REPO_SEARCH}?q={urllib.parse.quote_plus(query)}"
               f"&per_page={self.limit}&sort=stars&order=desc")
        try:
            response = self.transport.get(url, timeout=self.timeout, headers=self._headers())
        except SourceUnreachable as exc:
            return [], status(self.name, "unreachable", 0,
                              f"the GitHub API did not answer: {exc}")
        limited = rate_limit(response)
        if limited:
            when = limited.get("reset_at") or "later"
            return [], status(self.name, "rate_limited", 0,
                              f"GitHub's search quota is spent; it resets at {when}",
                              **limited)
        if response.status != 200:
            return [], status(self.name, "http_error", 0,
                              f"the GitHub API returned HTTP {response.status}")
        payload = response.json() or {}
        items = payload.get("items") or []
        found = []
        for item in items[: self.limit]:
            licence = None
            if isinstance(item.get("license"), dict):
                licence = item["license"].get("spdx_id")
                if licence in ("NOASSERTION", "NONE"):
                    licence = None
            found.append(result(
                name=item.get("full_name") or "",
                url=item.get("html_url") or "",
                description=item.get("description") or "",
                licence=licence,
                source=self.name,
            ))
        total = payload.get("total_count")
        reason = (f"{len(found)} of {total} matching repositories" if found
                  else "no repository matched the query")
        return found, status(self.name, "ok" if found else "empty", len(found), reason)

    def _code_search(self, query: str, allow: bool):
        if not self.token:
            return [], status(self.name, "skipped", 0,
                              "GitHub code search needs a token, so only repository search ran")
        if not allow:
            return [], status(self.name, "skipped", 0,
                              "code search was not attempted because the repository search "
                              "did not get through")
        url = (f"{self.CODE_SEARCH}?q={urllib.parse.quote_plus(query + ' in:file')}"
               f"&per_page={self.limit}")
        try:
            response = self.transport.get(url, timeout=self.timeout, headers=self._headers())
        except SourceUnreachable as exc:
            return [], status(self.name, "unreachable", 0,
                              f"the GitHub code search did not answer: {exc}")
        limited = rate_limit(response)
        if limited:
            return [], status(self.name, "rate_limited", 0,
                              "GitHub's code search quota is spent", **limited)
        if response.status != 200:
            return [], status(self.name, "http_error", 0,
                              f"GitHub code search returned HTTP {response.status}")
        payload = response.json() or {}
        found = []
        for item in (payload.get("items") or [])[: self.limit]:
            repository = (item.get("repository") or {}).get("full_name") or "?"
            path = item.get("path") or ""
            found.append(result(
                name=f"{repository}:{path}",
                url=item.get("html_url") or "",
                description=f"code match in {repository}",
                licence=None,
                source=self.name,
            ))
        return found, status(self.name, "ok" if found else "empty", len(found),
                             f"{len(found)} code matches" if found else "no code match")


class PyPISource(Source):
    """PyPI has no keyword search API, so ARM looks up exact package names.

    The names come from the need's own keywords; nothing is invented.
    """

    name = "pypi"
    PACKAGE = "https://pypi.org/pypi/{name}/json"

    def candidates(self, need: dict) -> list:
        names = []
        for word in terms(need, max_terms=PYPI_LOOKUPS + 2):
            name = re.sub(r"[^a-z0-9._-]+", "-", word.lower()).strip("-")
            if name and name not in names:
                names.append(name)
        return names[:PYPI_LOOKUPS]

    def search(self, need: dict):
        names = self.candidates(need)
        if not names:
            return [], status(self.name, "skipped", 0,
                              "the need holds no package-shaped word to look up")
        found, looked, states, notes = [], [], {}, []
        for name in names:
            results, state = self._package(name)
            states[name] = state["status"]
            notes.append(state["reason"])
            looked.append(name)
            found.extend(results)
        if found:
            state = status(self.name, "ok", len(found),
                           f"{len(found)} package(s) found by exact name ({', '.join(looked)}); "
                           "PyPI has no keyword search, so only those names were looked up")
        elif all(value == "unreachable" for value in states.values()):
            state = status(self.name, "unreachable", 0, "PyPI did not answer: " + "; ".join(notes))
        elif "rate_limited" in states.values():
            state = status(self.name, "rate_limited", 0, "; ".join(notes))
        elif "http_error" in states.values():
            state = status(self.name, "http_error", 0, "; ".join(notes))
        else:
            state = status(self.name, "empty", 0,
                           f"no package exists under the names {', '.join(looked)}")
        state["lookups"] = states
        return found, state

    def _package(self, name: str):
        url = self.PACKAGE.format(name=urllib.parse.quote(name))
        try:
            response = self.transport.get(url, timeout=self.timeout)
        except SourceUnreachable as exc:
            return [], status(self.name, "unreachable", 0, f"PyPI did not answer: {exc}")
        if response.status == 404:
            return [], status(self.name, "not_found", 0, f"no package named {name}")
        limited = rate_limit(response)
        if limited:
            return [], status(self.name, "rate_limited", 0, "PyPI answered HTTP 429", **limited)
        if response.status != 200:
            return [], status(self.name, "http_error", 0, f"PyPI returned HTTP {response.status}")
        info = (response.json() or {}).get("info") or {}
        found = [result(
            name=info.get("name") or name,
            url=info.get("project_url") or info.get("package_url")
                or f"https://pypi.org/project/{name}/",
            description=info.get("summary") or "",
            licence=self._licence(info),
            source=self.name,
        )]
        return found, status(self.name, "found", 1, f"{name} {info.get('version', '')}".strip())

    @staticmethod
    def _licence(info: dict):
        expression = info.get("license_expression")
        if expression:
            return one_line(expression, 60)
        for classifier in info.get("classifiers") or []:
            if classifier.startswith("License :: OSI Approved ::"):
                return one_line(classifier.split("::")[-1], 60)
        text = info.get("license") or ""
        if text and text.upper() not in ("UNKNOWN", "NONE"):
            line = one_line(text, 60)
            if len(" ".join(str(text).split())) <= 60:
                return line
        for classifier in info.get("classifiers") or []:
            if classifier.startswith("License ::"):
                return one_line(classifier.split("::")[-1], 60)
        return None


class HuggingFaceSource(Source):
    name = "huggingface"
    MODELS = "https://huggingface.co/api/models"
    DATASETS = "https://huggingface.co/api/datasets"

    def search(self, need: dict):
        query = query_for(need)
        found, states = [], {}
        for kind, base in (("model", self.MODELS), ("dataset", self.DATASETS)):
            results, state = self._kind(kind, base, query)
            states[kind] = state["status"]
            found.extend(results)
        if found:
            state = status(self.name, "ok", len(found),
                           f"{len(found)} result(s) for {query!r} across models and datasets")
        elif "rate_limited" in states.values():
            state = status(self.name, "rate_limited", 0, "Hugging Face answered HTTP 429")
        elif all(value == "unreachable" for value in states.values()):
            state = status(self.name, "unreachable", 0, "Hugging Face did not answer")
        elif "http_error" in states.values():
            state = status(self.name, "http_error", 0, "Hugging Face returned an HTTP error")
        else:
            state = status(self.name, "empty", 0, f"nothing matched {query!r}")
        state["lookups"] = states
        return found, state

    def _kind(self, kind: str, base: str, query: str):
        url = (f"{base}?search={urllib.parse.quote_plus(query)}"
               f"&limit={self.limit}&sort=downloads&direction=-1")
        try:
            response = self.transport.get(url, timeout=self.timeout)
        except SourceUnreachable as exc:
            return [], status(self.name, "unreachable", 0, f"Hugging Face did not answer: {exc}")
        limited = rate_limit(response)
        if limited:
            return [], status(self.name, "rate_limited", 0,
                              "Hugging Face answered HTTP 429", **limited)
        if response.status != 200:
            return [], status(self.name, "http_error", 0,
                              f"Hugging Face returned HTTP {response.status}")
        items = response.json() or []
        if not isinstance(items, list):
            items = []
        found = []
        for item in items[: self.limit]:
            identifier = item.get("id") or item.get("modelId") or ""
            if not identifier:
                continue
            url = (f"https://huggingface.co/{identifier}" if kind == "model"
                   else f"https://huggingface.co/datasets/{identifier}")
            found.append(result(
                name=identifier,
                url=url,
                description=self._description(item, kind),
                licence=self._licence(item),
                source=self.name,
            ))
        return found, status(self.name, "ok" if found else "empty", len(found),
                             f"{len(found)} {kind}s" if found else f"no {kind} matched")

    @staticmethod
    def _description(item: dict, kind: str) -> str:
        parts = []
        if item.get("pipeline_tag"):
            parts.append(str(item["pipeline_tag"]))
        if item.get("library_name"):
            parts.append(str(item["library_name"]))
        if not parts:
            tags = [tag for tag in item.get("tags") or []
                    if isinstance(tag, str) and not tag.startswith(
                        ("region:", "license:", "deploy:", "arxiv:", "dataset:", "endpoints"))]
            parts = tags[:3]
        return f"{kind}: " + " · ".join(parts) if parts else kind

    @staticmethod
    def _licence(item: dict):
        for tag in item.get("tags") or []:
            if isinstance(tag, str) and tag.startswith("license:"):
                return tag.split(":", 1)[1] or None
        return None


# -- the search ---------------------------------------------------------------

def offline_requested() -> bool:
    return str(os.environ.get("ARM_OFFLINE", "")).strip().lower() in ("1", "true", "yes")


class SourceSearch:
    """Searches every free source in turn and reports what each one said."""

    wired = True

    def __init__(self, transport=None, limit=DEFAULT_LIMIT, timeout=DEFAULT_TIMEOUT,
                 sources=None, offline=None):
        self.transport = transport
        self.limit = limit
        self.timeout = timeout
        self.offline = offline_requested() if offline is None else bool(offline)
        self.sources = sources if sources is not None else [
            GitHubSource(transport=transport, limit=limit, timeout=timeout),
            PyPISource(transport=transport, limit=limit, timeout=timeout),
            HuggingFaceSource(transport=transport, limit=limit, timeout=timeout),
        ]

    def search(self, need: dict) -> dict:
        query = query_for(need)
        if self.offline:
            return {
                "wired": True,
                "enabled": False,
                "query": query,
                "results": [],
                "searched": [],
                "sources": {source.name: status(source.name, "skipped", 0,
                                                "offline mode (ARM_OFFLINE): no source was contacted")
                            for source in self.sources},
                "reason": "offline mode: no source was contacted",
            }
        results, states = [], {}
        for source in self.sources:
            found, state = source.search(need)
            states[source.name] = state
            results.extend(found)
        searched = [name for name, state in states.items()
                    if state["status"] in ("ok", "empty")]
        return {
            "wired": True,
            "enabled": True,
            "query": query,
            "results": results,
            "searched": searched,
            "sources": states,
            "reason": summarise(states, results),
        }

    def to_dict(self) -> dict:
        return {
            "wired": self.wired,
            "adapter": "+".join(source.name for source in self.sources),
            "limit": self.limit,
            "timeout_seconds": self.timeout,
            "offline": self.offline,
        }

    def describe(self) -> list:
        return [source.describe() for source in self.sources]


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
