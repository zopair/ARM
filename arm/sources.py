"""Search of free, open-source sources outside the library.

Version 1 ships the interface and a stub that returns nothing, on purpose: a
source search that pretends to have looked is worse than one that says it did
not. A real search (for example the GitHub code search API) plugs in here.
"""

from __future__ import annotations


class SourceSearch:
    wired = False

    def search(self, need: dict) -> dict:
        return {
            "wired": self.wired,
            "results": [],
            "searched": [],
            "reason": "no source adapter is wired in version 1; the library was searched first and the gap was built",
        }

    def to_dict(self) -> dict:
        return {"wired": self.wired, "adapter": None}
