"""Report: one table over every task, built from the attempt log.

The table is the same table that is written to `reports/attempts.md`, so the
numbers in a report can be reproduced from `logs/attempts.jsonl` alone. A task
with no attempt yet shows "not run yet" in every column the log would have
filled; a log written before the attempt record existed still reports what its
step records can support, and says "not recorded" for the rest.
"""

from __future__ import annotations

import json
from pathlib import Path

from arm.logs import AttemptLog
from arm.task import Task, TaskSpecError

COLUMNS = (
    "Task",
    "Type",
    "Capability",
    "Acceptance criterion",
    "Acceptance result",
    "Tool",
    "Source",
    "Duration (ms)",
    "Model calls",
    "Gates",
    "Attempts",
    "Routes",
    "Blocker",
    "Cause",
    "Remedy",
)

NOT_RUN = "not run yet"
NOT_RECORDED = "not recorded"
DEFAULT_OUT = "reports/attempts.md"


def task_paths(root) -> list:
    root = Path(root)
    paths = []
    for base in (root / "tasks", root / "tasks" / "trials"):
        paths.extend(sorted(base.glob("*.task.json")))
    return paths


def _gates_text(value) -> str:
    if not isinstance(value, dict):
        return NOT_RECORDED
    parts = [f"{name}: {state}" for name, state in value.items()]
    return ", ".join(parts) if parts else NOT_RECORDED


def _tool_text(value) -> tuple:
    if not isinstance(value, dict):
        return NOT_RECORDED, NOT_RECORDED
    if value.get("name") is None and value.get("source") is None:
        return "none", "none"
    return value.get("name") or NOT_RECORDED, value.get("source") or NOT_RECORDED


def _routes_text(routes) -> str:
    if not isinstance(routes, list) or not routes:
        return NOT_RECORDED
    parts = []
    for route in routes:
        if not isinstance(route, dict):
            continue
        text = f"{route.get('id') or '-'} {route.get('kind') or '?'}: {route.get('outcome') or '?'}"
        if route.get("reason"):
            text += f" ({route['reason']})"
        parts.append(text)
    return "; ".join(parts) or NOT_RECORDED


def _from_attempt(record: dict) -> dict:
    acceptance = record.get("acceptance") if isinstance(record.get("acceptance"), dict) else {}
    tool, source = _tool_text(record.get("tool"))
    return {
        "Acceptance criterion": " / ".join(acceptance.get("criteria") or []) or NOT_RECORDED,
        "Acceptance result": acceptance.get("result") or NOT_RECORDED,
        "Tool": tool,
        "Source": source,
        "Duration (ms)": record.get("duration_ms", NOT_RECORDED),
        "Model calls": record.get("model_calls", NOT_RECORDED),
        "Gates": _gates_text(record.get("gates")),
        "Routes": _routes_text(record.get("routes")),
        "Blocker": record.get("blocker") or "-",
        "Cause": record.get("cause") or "-",
        "Remedy": record.get("remedy") or "-",
    }


def _from_events(events: list) -> dict:
    """Best effort for a log written before the attempt record existed."""
    tests = [event for event in events if event.get("step") == "test"]
    plans = [event for event in events if event.get("step") == "plan"]
    refused = [event for event in events if event.get("step") == "refused"]
    last_test = tests[-1] if tests else {}
    return {
        "Acceptance criterion": NOT_RECORDED,
        "Acceptance result": ("passed" if last_test.get("passed") else "failed") if last_test else NOT_RUN,
        "Tool": last_test.get("tool") or NOT_RECORDED,
        "Source": last_test.get("source") or NOT_RECORDED,
        "Duration (ms)": NOT_RECORDED,
        "Model calls": NOT_RECORDED,
        "Gates": NOT_RECORDED,
        "Blocker": (refused[-1].get("reason") or "-") if refused else "-",
        "Cause": "-",
        "Remedy": "-",
        "Attempts": len(plans) or 1,
        "Routes": NOT_RECORDED,
    }


def read_records(root) -> list:
    """The log, skipping a line that was half written when the run died."""
    path = AttemptLog(root).path
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def build_rows(root) -> list:
    root = Path(root)
    records = read_records(root)
    rows = []
    for path in task_paths(root):
        try:
            task = Task.load(path)
        except TaskSpecError as exc:
            row = {column: NOT_RUN for column in COLUMNS}
            row.update({"Task": path.name, "Type": "invalid", "Blocker": str(exc), "Cause": "task file refused"})
            rows.append(row)
            continue

        row = {
            "Task": task.id,
            "Type": task.task_type,
            "Capability": task.need["capability"],
        }
        attempts = [record for record in records
                    if record.get("task") == task.id and record.get("step") == "attempt"]
        events = [record for record in records
                  if record.get("task") == task.id and record.get("step") != "attempt"]

        if attempts:
            row.update(_from_attempt(attempts[-1]))
            row["Attempts"] = len(attempts)
        elif events:
            row.update(_from_events(events))
        else:
            for column in COLUMNS:
                row.setdefault(column, NOT_RUN)
        rows.append(row)
    return rows


def render_markdown(rows: list) -> str:
    def cell(value) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ")

    lines = ["| " + " | ".join(COLUMNS) + " |",
             "|" + "|".join([" --- "] * len(COLUMNS)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(cell(row.get(column, NOT_RUN)) for column in COLUMNS) + " |")
    return "\n".join(lines) + "\n"


def write_report(root, out=None) -> tuple:
    root = Path(root)
    text = render_markdown(build_rows(root))
    path = Path(out) if out else root / DEFAULT_OUT
    if not path.is_absolute():
        path = root / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text, path
