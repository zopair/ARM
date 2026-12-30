"""Prompt construction and answer parsing for model-built tools.

Every provider that asks a model for a tool uses the same request shapes and the
same answer validation. Keeping them together, apart from the rotation that
chooses which provider answers, leaves each module with a single dependency
direction.
"""

from __future__ import annotations

from arm.providers import BuildResult
from arm.providers.gemini import (build_different_prompt, build_prompt,
                                  build_reduced_prompt, build_repair_prompt)
from arm.providers.toolcode import parse_answer


def build_request(need: dict, acceptance: dict | None = None) -> str:
    return build_prompt(need, acceptance)


def repair_request(need: dict, acceptance: dict | None, code: str, failure: str) -> str:
    return build_repair_prompt(need, acceptance, code, failure)


def different_request(need: dict, acceptance: dict | None, previous: str) -> str:
    return build_different_prompt(need, acceptance, previous)


def reduced_request(need: dict, acceptance: dict | None, failure: str) -> str:
    return build_reduced_prompt(need, acceptance, failure)


def parse_tool(answer: str) -> dict:
    return parse_answer(answer)


def build_result(need: dict, tool: dict, provider_name: str) -> BuildResult:
    capability = need.get("capability") or "unnamed gap"
    return BuildResult(
        name=tool["name"],
        code=tool["contents"],
        entry="run",
        purpose=f"Built by the model for the gap: {capability}.",
        inputs=["text: str", "params: dict"],
        outputs=["dict with output: str"],
        keywords=list(need.get("keywords") or []),
        params=dict(need.get("params") or {}),
        licence="in-repo (no separate licence)",
        source=f"built by ARM via the {provider_name} provider (gap: {capability})",
    )
