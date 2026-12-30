"""Model provider interface.

ARM asks a provider for two things: a plan for the task, and the source of a
tool that fills a gap the library could not. Version 1 ships only the dry-run
provider, which answers deterministically with no key, no network and no cost.
"""

from __future__ import annotations

from dataclasses import dataclass, field


class ProviderError(RuntimeError):
    pass


@dataclass
class BuildResult:
    name: str
    code: str
    entry: str
    purpose: str
    inputs: list
    outputs: list
    keywords: list
    params: dict = field(default_factory=dict)
    licence: str = "in-repo"
    source: str = "built by ARM"


class Provider:
    name = "abstract"
    makes_network_calls = False

    def plan(self, task) -> dict:
        raise NotImplementedError

    def build(self, need: dict) -> BuildResult:
        raise NotImplementedError
