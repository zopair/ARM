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

The shared transport, result types and normalisation helpers live in
``arm.source_core``; the three vendor adapters live in ``arm.source_adapters``.
This module keeps the public API and the multi-source search orchestration.
"""

from __future__ import annotations

from arm.source_adapters import GitHubSource, HuggingFaceSource, PyPISource
from arm.source_core import (
    DEFAULT_LIMIT,
    DEFAULT_TIMEOUT,
    LIMITS,
    PYPI_LOOKUPS,
    RESULT_KEYS,
    STOPWORDS,
    USER_AGENT,
    HttpTransport,
    Response,
    Source,
    SourceUnreachable,
    offline_requested,
    one_line,
    query_for,
    rate_limit,
    result,
    status,
    summarise,
    terms,
)

__all__ = [
    "DEFAULT_LIMIT",
    "DEFAULT_TIMEOUT",
    "LIMITS",
    "PYPI_LOOKUPS",
    "RESULT_KEYS",
    "STOPWORDS",
    "USER_AGENT",
    "GitHubSource",
    "HttpTransport",
    "HuggingFaceSource",
    "PyPISource",
    "Response",
    "Source",
    "SourceSearch",
    "SourceUnreachable",
    "offline_requested",
    "one_line",
    "query_for",
    "rate_limit",
    "result",
    "status",
    "summarise",
    "terms",
]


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
