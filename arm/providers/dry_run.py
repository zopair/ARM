"""Dry-run provider: deterministic, offline, no key, no cost.

It stands in for a model. Its answers come from a small registry of seed
implementations kept next to it, so the whole harness can run and its tests can
pass with zero API calls. A real provider is a later version, and is not wired
here.
"""

from __future__ import annotations

from pathlib import Path

from arm.providers.base import BuildResult, Provider, ProviderError

SEED_DIR = Path(__file__).resolve().parent / "seed_tools"

# capability stated in a task's need -> the tool that answers it
SEED_TOOLS = {
    "dedupe lines of text": {
        "name": "dedupe_lines",
        "file": "dedupe_lines.py",
        "entry": "run",
        "purpose": "Remove duplicate lines from text, keeping the first or the last occurrence.",
        "inputs": ["text: str", "params: dict with ignore_case (bool), keep ('first'|'last'), key_pattern (str|None)"],
        "outputs": ["dict with output: str, kept: int, removed: int"],
        "keywords": ["dedupe", "unique", "duplicates", "lines", "list", "text", "urls", "emails", "csv column"],
        "params": {"ignore_case": True, "keep": "first", "key_pattern": None},
    }
}


class DryRunProvider(Provider):
    name = "dry-run"
    makes_network_calls = False

    def plan(self, task) -> dict:
        return {
            "provider": self.name,
            "command": task.command,
            "acceptance": task.acceptance_summary(),
            "steps": [
                "state the acceptance criteria (input, exact output, success conditions)",
                "search the library index for a tool that already does this",
                "search free open-source sources when the library has no hit",
                "build only the missing piece when nothing fits",
                "test the tool in isolation against a known input and expected output",
                "log the attempt",
                "promote the tool into the library and run the task",
            ],
        }

    def build(self, need: dict) -> BuildResult:
        spec = SEED_TOOLS.get(need.get("capability", ""))
        if not spec:
            raise ProviderError(
                "the dry-run provider has no seed implementation for capability "
                f"{need.get('capability')!r}; a real provider is not wired in version 1"
            )
        code = (SEED_DIR / spec["file"]).read_text(encoding="utf-8")
        return BuildResult(
            name=spec["name"],
            code=code,
            entry=spec["entry"],
            purpose=spec["purpose"],
            inputs=spec["inputs"],
            outputs=spec["outputs"],
            keywords=spec["keywords"],
            params=spec["params"],
            licence="in-repo (no separate licence)",
            source=f"built by ARM via {self.name} provider (gap: {need.get('capability')})",
        )
