"""Task files: a command plus the acceptance criteria defined before any work."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


class TaskSpecError(ValueError):
    """The task file does not define what success means, so ARM refuses to run it."""


@dataclass
class Task:
    id: str
    command: str
    input_path: str
    input_format: str
    output_name: str
    output_format: str
    expected_path: str
    success: list = field(default_factory=list)
    need: dict = field(default_factory=dict)
    path: Path | None = None
    task_type: str = "general"

    @classmethod
    def load(cls, path) -> "Task":
        path = Path(path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise TaskSpecError(f"{path}: not valid JSON ({exc})") from exc
        return cls.from_dict(raw, path=path)

    @classmethod
    def from_dict(cls, raw: dict, path=None) -> "Task":
        missing = [key for key in ("id", "command", "acceptance", "need") if not raw.get(key)]
        if missing:
            raise TaskSpecError(
                "task is missing " + ", ".join(missing) +
                "; a task without a command, acceptance criteria and a stated need is not runnable"
            )
        acceptance = raw["acceptance"]
        if not isinstance(acceptance, dict):
            raise TaskSpecError("acceptance must be an object with input, output, expected and success")
        for key in ("input", "output", "expected"):
            block = acceptance.get(key)
            if not isinstance(block, dict) or not block.get("path"):
                raise TaskSpecError(f"acceptance.{key}.path is required; define the exact input and output before work starts")
        success = acceptance.get("success")
        if not isinstance(success, list) or not success:
            raise TaskSpecError("acceptance.success must list at least one condition; without it success cannot be judged")
        need = raw["need"]
        if not isinstance(need, dict) or not need.get("capability"):
            raise TaskSpecError("need.capability is required; it is what the library is searched for")
        keywords = need.get("keywords") or []
        if not isinstance(keywords, list):
            raise TaskSpecError("need.keywords must be a list")
        return cls(
            id=str(raw["id"]),
            command=str(raw["command"]),
            input_path=str(acceptance["input"]["path"]),
            input_format=str(acceptance["input"].get("format", "text/plain")),
            output_name=str(acceptance["output"]["path"]),
            output_format=str(acceptance["output"].get("format", "text/plain")),
            expected_path=str(acceptance["expected"]["path"]),
            success=[str(item) for item in success],
            need={"capability": str(need["capability"]), "keywords": [str(k) for k in keywords],
                  "params": dict(need.get("params") or {})},
            path=Path(path) if path else None,
            task_type=str(raw.get("type") or "general"),
        )

    def acceptance_summary(self) -> dict:
        return {
            "input": {"path": self.input_path, "format": self.input_format},
            "output": {"path": self.output_name, "format": self.output_format},
            "expected": self.expected_path,
            "success": self.success,
        }
