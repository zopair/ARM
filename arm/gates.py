"""Code gates: ruff, bandit and the isolated test.

A gate is recorded, not enforced, so a failing gate does not stop a task. A
gate that is not installed is recorded as "not installed": a gate that did not
run is not a gate that passed.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

NOT_INSTALLED = "not installed"
PASSED = "passed"
FAILED = "failed"
NOT_RUN = "not run"


def _run(command, timeout=120) -> str:
    try:
        done = subprocess.run(command, check=False, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return FAILED
    return PASSED if done.returncode == 0 else FAILED


def ruff(path) -> str:
    if not shutil.which("ruff"):
        return NOT_INSTALLED
    return _run(["ruff", "check", "--quiet", "--no-cache", "--select", "E4,E7,E9,F", str(path)])


def bandit(path) -> str:
    if not shutil.which("bandit"):
        return NOT_INSTALLED
    return _run(["bandit", "-q", "-ll", str(path)])


def code_gates(path) -> dict:
    """Ruff and bandit over one file, or "not run" when there is no file yet."""
    if path is None or not Path(path).exists():
        return {"ruff": NOT_RUN, "bandit": NOT_RUN}
    return {"ruff": ruff(path), "bandit": bandit(path)}
