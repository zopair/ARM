"""Construction helpers for the runner's default collaborators.

Keeping task loading, library access, provider creation and source search in
small boundary modules keeps the runner entry point within the architecture's
fan-out budget while preserving the exact defaults tests and the CLI rely on.
"""

from __future__ import annotations

from arm.library import Library
from arm.providers import DryRunProvider


def make_library(root):
    return Library(root)


def resolve_provider(provider):
    return provider or DryRunProvider()


def search_sources(source_search, need):
    if not source_search:
        from arm.sources import SourceSearch

        source_search = SourceSearch()
    return source_search.search(need)


__all__ = ["make_library", "resolve_provider", "search_sources"]
