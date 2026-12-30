"""What every provider's answer has to satisfy, and the brief they are given.

A model, or a coding agent, proposes the source of one small tool. Nothing it
says about that source counts: the file has to parse, it has to expose
``run(text, params)``, and the promotion gates decide the rest.
"""

from __future__ import annotations

import ast
import json
import re

from arm.providers.base import ProviderError

SAFE_FILE = re.compile(r"^[a-z][a-z0-9_]*\.py$")


def slug(text: str, limit: int = 40) -> str:
    """A safe tool name from a capability description."""
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    name = "_".join(words)[:limit].strip("_")
    if not name:
        return "tool"
    if not name[0].isalpha():
        name = "tool_" + name
    return name


def validate_tool(data: dict) -> dict:
    """Check the file name and the source before either goes near the sandbox."""
    path = str(data.get("path") or "").strip()
    contents = data.get("contents")
    if not path:
        raise ProviderError("the answer has no file path")
    if "/" in path or "\\" in path or ".." in path:
        raise ProviderError(f"the file path {path!r} is not a plain file name")
    if not SAFE_FILE.match(path):
        raise ProviderError(
            f"the file path {path!r} is not lowercase letters, digits and underscores ending in .py"
        )
    if not isinstance(contents, str) or not contents.strip():
        raise ProviderError("the answer has no tool source")
    try:
        tree = ast.parse(contents)
    except SyntaxError as exc:
        raise ProviderError(
            f"the answer is not valid Python: {exc.msg} (line {exc.lineno})"
        ) from exc
    entries = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "run"
        and len(node.args.args) >= 2
    ]
    if not entries:
        raise ProviderError("the answer has no top-level run(text, params) function")
    return {"path": path, "name": path[:-3], "contents": contents}


def parse_answer(answer: str) -> dict:
    """Turn a model answer that should be {"path", "contents"} into a checked tool."""
    text = (answer or "").strip()
    if not text:
        raise ProviderError("the model returned an empty answer")
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*[ \t]*\r?\n?", "", text)
        text = re.sub(r"\r?\n?```[ \t]*$", "", text).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ProviderError("the model's answer is not a JSON object with path and contents") from None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ProviderError(
                f"the model's answer is not valid JSON: {exc.msg} (line {exc.lineno})") from exc
    if not isinstance(data, dict):
        raise ProviderError("the model's answer is not a JSON object with path and contents")
    return validate_tool(data)


def task_brief(need: dict, acceptance: dict | None = None) -> str:
    """The gap, the rules a tool must keep, and the acceptance criteria."""
    capability = need.get("capability") or "an unnamed gap"
    keywords = ", ".join(need.get("keywords") or []) or "none"
    params = json.dumps(need.get("params") or {}, ensure_ascii=False)
    acceptance = acceptance or {}
    lines = [
        "The tool must:",
        "- be one Python 3.10 file using only the standard library",
        "- make no network call, write no file, start no process, read no environment variable",
        "- define exactly one entry point, def run(text, params), where text is the whole input as a",
        "  string and params is the dict given below",
        '- return a dict with a string key "output" holding the exact output text, plus simple',
        "  metadata keys if they help (numbers or short strings)",
        "- stay small: aim for under 60 lines, no classes unless the job needs one",
        "- print nothing",
        "- be written the way `ruff format` writes it, with lines under 88 characters, and have no",
        "  unused imports or variables (`ruff check` must report nothing)",
        "- contain nothing bandit reports: no exec, no subprocess, no shell, no hard-coded secret",
        "  or key, no file write, no socket",
        "",
        f"Gap to fill: {capability}",
        f"Keywords: {keywords}",
        f"params that will be passed to run: {params}",
    ]
    if acceptance:
        lines += [
            "",
            "Acceptance criteria, fixed before the work started:",
            f"- input: {(acceptance.get('input') or {}).get('format', 'text/plain')} at "
            f"{(acceptance.get('input') or {}).get('path', 'the task input')}",
        ]
        sample = acceptance.get("input_sample") or ""
        if sample:
            lines.append("  first lines of the real input:")
            for line in sample.splitlines():
                lines.append(f"    {line}")
        lines.append(
            f"- output: {(acceptance.get('output') or {}).get('path', 'the task output')} "
            f"({(acceptance.get('output') or {}).get('format', 'text/plain')}), compared byte for byte "
            "with a known expected output"
        )
        if acceptance.get("pieces"):
            lines.append(
                f"- the input is handled in {acceptance['pieces']} pieces: the tool runs once on each "
                "piece and the outputs are joined in order"
            )
        success = acceptance.get("success") or []
        if success:
            lines.append("- success conditions:")
            for position, condition in enumerate(success, start=1):
                lines.append(f"  {position}. {condition}")
    experience = acceptance.get("prior_experience") or []
    if experience:
        lines += [
            "",
            "Relevant prior ARM experience (use as evidence, not as an absolute rule):",
        ]
        for lesson in experience:
            tool = lesson.get("tool") or "unnamed tool"
            failed = ", ".join(lesson.get("failed_gates") or [])
            lines.append(f"- {tool} previously failed: {failed}. Avoid repeating the same failure.")
    lines += [
        "",
        "The tool runs in an isolated process on the real input and its output is compared byte for",
        "byte with the expected output, so match it exactly, including whether the last line ends",
        "with a newline.",
    ]
    return "\n".join(lines)
