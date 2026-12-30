"""Source adapters for GitHub, PyPI and Hugging Face.

Each adapter uses the shared transport, result shape and status helpers from
``arm.source_core`` and reports its own failures without raising.
"""

from __future__ import annotations

import os
import re
import urllib.parse

from arm.source_core import (
    PYPI_LOOKUPS,
    Source,
    SourceUnreachable,
    one_line,
    query_for,
    rate_limit,
    result,
    status,
    terms,
)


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
