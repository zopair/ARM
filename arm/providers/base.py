"""Model provider interface.

ARM asks a provider for two things: a plan for the task, and the source of a
tool that fills a gap the library could not. Version 1 shipped only the dry-run
provider, which answers deterministically with no key, no network and no cost.
Version 2 adds the gemini provider beside it; the interface is unchanged apart
from an optional acceptance argument, so a provider can be shown the criteria a
tool has to meet.
"""

from __future__ import annotations

from dataclasses import dataclass, field

PLAN_STEPS = [
    "state the acceptance criteria (input, exact output, success conditions)",
    "search the library index for a tool that already does this",
    "search free open-source sources when the library has no hit",
    "build only the missing piece when nothing fits",
    "run the promotion gates: ruff, bandit, then the isolated test",
    "on a gate failure climb the ladder: one repair, then a stronger model or a reduced tool",
    "report the gap when nothing passes, and never call a gated-out result complete",
    "log the attempt",
    "promote the tool into the library and run the task",
]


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
    #: true when the provider can be asked once more with the gate output
    supports_repair = False
    #: true when the provider can retry once on a stronger model
    supports_escalation = False

    def plan(self, task) -> dict:
        raise NotImplementedError

    def build(self, need: dict, acceptance: dict | None = None) -> BuildResult:
        """Return the source of one tool for this gap.

        ``acceptance`` is the task's acceptance criteria (input, output,
        expected, success conditions, plus a short input sample), so a model
        provider can be asked for a tool that actually meets them. A provider
        that ignores it keeps working.
        """
        raise NotImplementedError

    def repair(self, need: dict, acceptance: dict | None = None, code: str = "",
               failure: str = "") -> BuildResult:
        """One more attempt, with the exact gate output. Only after a failed gate."""
        raise ProviderError(f"the {self.name} provider cannot repair a failed build")

    def escalate(self, need: dict, acceptance: dict | None = None, code: str = "",
                 failure: str = "") -> BuildResult:
        """One attempt on a stronger model, after a repair also failed its gates."""
        raise ProviderError(f"the {self.name} provider has no stronger model to escalate to")

    def rebuild(self, need: dict, acceptance: dict | None = None, previous: str = "") -> BuildResult:
        """A fresh build that must not repeat the approach that already failed."""
        raise ProviderError(f"the {self.name} provider cannot rebuild on a different method")

    def reduce(self, need: dict, acceptance: dict | None = None, failure: str = "") -> BuildResult:
        """The smallest useful piece of the gap, when the full tool cannot pass."""
        raise ProviderError(f"the {self.name} provider cannot reduce the gap to a smaller tool")
