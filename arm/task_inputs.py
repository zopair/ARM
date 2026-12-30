"""Task loading, attempt log access, and prior-lesson lookup for the runner.

These helpers are the thin I/O boundary around a task run: they load the task,
read its input and expected output, open its attempt log and expose the log
views the report command consumes. Keeping them out of the routing engine lets
the route planner depend on one small module instead of the whole task layer.
"""

from __future__ import annotations

from pathlib import Path

from arm.learning import prior_experience
from arm.logs import AttemptLog
from arm.task import Task, TaskSpecError

DEFAULT_ROOT = Path(__file__).resolve().parents[1]


class TaskFailed(RuntimeError):
    pass


def _read(path: Path) -> str:
    if not path.exists():
        raise TaskFailed(f"missing file: {path}")
    return path.read_text(encoding="utf-8")


def load_task(task_path):
    """Load a task specification from disk."""
    return Task.load(task_path)


def open_log(root):
    """Open the attempt log for one repository root."""
    return AttemptLog(root)


def read_inputs(task, root):
    """Read the task input and expected output with missing-file errors."""
    return (_read(root / task.input_path), _read(root / task.expected_path))


def experience_for(log, capability):
    """Prior lessons for a capability, read from the attempt log."""
    return prior_experience(log.read(), capability)


def read_log(root=None) -> list:
    root = Path(root) if root else DEFAULT_ROOT
    return AttemptLog(root).read()


def log_lines(root=None) -> str:
    path = AttemptLog(root or DEFAULT_ROOT).path
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def routes_by_task(root=None) -> dict:
    """Every route of every task in the attempt log, ready for the report command."""
    tasks = {}
    for record in read_log(root):
        task_id = record.get("task")
        bucket = tasks.setdefault(task_id, {"task": task_id, "routes": [], "skipped": [],
                                            "outcome": None})
        if record["step"] == "route_start":
            bucket["routes"].append({"id": record.get("route"), "kind": record.get("kind"),
                                     "plan": record.get("plan"), "outcome": "running",
                                     "reason": "", "tool": None, "gates": None,
                                     "duration_s": None, "model_calls": None})
        elif record["step"] == "route_end":
            for route in bucket["routes"]:
                if route["id"] == record.get("route"):
                    route.update({key: record.get(key) for key in
                                  ("outcome", "reason", "tool", "gates", "duration_s", "model_calls")})
        elif record["step"] == "route_skipped":
            bucket["skipped"].append({"kind": record.get("kind"), "reason": record.get("reason")})
        elif record["step"] in ("run", "gap_report"):
            bucket["outcome"] = record["step"]
    return tasks


__all__ = [
    "DEFAULT_ROOT",
    "TaskFailed",
    "TaskSpecError",
    "_read",
    "experience_for",
    "load_task",
    "log_lines",
    "open_log",
    "read_inputs",
    "read_log",
    "routes_by_task",
]
