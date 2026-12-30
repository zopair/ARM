"""A sealed copy of the measuring code, taken before a candidate can touch anything.

`reference_architecture` and `reference_evaluation_summary` already run the
baseline's copy rather than the candidate's. That is not enough on its own: the
baseline is a working tree, and a working tree can change between the moment a
candidate is prepared and the moment it is judged. This seals the code and the
scenarios into a private directory first, records the commit it was taken from, and
lets the verdict read only that.

What it does not do: it does not make the code correct, and it cannot seal the
interpreter. It removes the candidate, and anything else that happens to the
working tree, from the path between a tree and its verdict.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

#: What the verdict is allowed to read. Anything not here is not part of the
#: reference: the candidate's own source is judged, never used to judge.
SEALED = ("arm/architecture.py", "arm/benchmark.py", "arm/self_development.py",
          "arm/tracks.py", "arm/cycle_record.py", "arm/library.py", "arm/logs.py",
          "arm/development_plan.py", "arm/evolution.py", "arm/gates.py",
          "arm/sandbox.py", "arm/import_probe.py", "arm/versions.py",
          "evaluation", "fixtures", "tasks")


def _digest(root: Path) -> dict:
    """The same shape as tree_fingerprint, so a seal and a tree can be compared."""
    digest = hashlib.sha256()
    files = 0
    for path in sorted(root.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
            files += 1
    return {"sha256": digest.hexdigest(), "files": files}


def head_sha(root) -> str | None:
    try:
        completed = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root),
                                   capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() or None if completed.returncode == 0 else None


def seal(root, destination=None) -> dict:
    """Copy the measuring code into a private directory and record where it came from."""
    root = Path(root).resolve()
    target = Path(destination) if destination else Path(
        tempfile.mkdtemp(prefix="arm-reference-"))
    for relative in SEALED:
        source = root / relative
        if not source.exists():
            continue
        goal = target / relative
        if source.is_dir():
            shutil.copytree(source, goal, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            goal.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, goal)
    # The package has to import from the seal, so its own __init__ comes along.
    init = root / "arm" / "__init__.py"
    if init.is_file():
        (target / "arm").mkdir(parents=True, exist_ok=True)
        shutil.copy2(init, target / "arm" / "__init__.py")
    return {"path": str(target), "sha": head_sha(root), "fingerprint": _digest(target),
            "sealed_from": str(root), "python": sys.version.split()[0]}


def describe(sealed: dict) -> str:
    return json.dumps({key: sealed.get(key) for key in ("sha", "fingerprint", "path")},
                      sort_keys=True)
