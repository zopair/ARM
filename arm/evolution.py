"""Candidate evaluation, regression rejection, and recoverable version archives."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


IGNORED_DIRS = {".git", ".arm", "__pycache__", ".pytest_cache", ".mypy_cache",
                ".venv", "venv", ".tox", "node_modules"}


def _ignore(directory, names):
    """What a candidate copy leaves behind: runtime state, never tracked evidence.

    ``logs/attempts.jsonl`` is tracked evidence and a baseline test reads it, so
    dropping the whole ``logs`` directory made that test fail in every candidate
    for a reason that had nothing to do with the candidate. Only the untracked
    ``*.jsonl`` scratch under ``logs/`` is dropped.
    """
    ignored = []
    for name in names:
        path = Path(directory) / name
        if name in IGNORED_DIRS or name.endswith(".pyc"):
            ignored.append(name)
        elif path.is_dir() and name == "logs":
            continue
        elif name.endswith(".jsonl") and name != "attempts.jsonl":
            ignored.append(name)
    return ignored


def _validate_separate_workspace(source_root, candidate_root):
    source = Path(source_root).resolve()
    candidate = Path(candidate_root).resolve()
    if candidate == source or source in candidate.parents or candidate in source.parents:
        raise ValueError("candidate path must be separate from the source checkout")
    if not candidate.is_dir():
        raise FileNotFoundError(candidate)
    return source, candidate


def create_candidate(source_root, candidate_path) -> Path:
    """Create a clean candidate workspace; never modify or delete existing data."""
    source = Path(source_root).resolve()
    target = Path(candidate_path).resolve()
    if target == source or source in target.parents or target in source.parents:
        raise ValueError("candidate path must be separate from the source checkout")
    if target.exists():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, ignore=_ignore)
    return target


def clean_env(root) -> dict:
    """The environment a tree's own tests run in: its own imports, nothing inherited.

    A subprocess that inherits ``PYTHONPATH`` can import the other tree's modules
    while its working directory says otherwise, which makes a candidate's suite
    pass or fail on the baseline's code.
    """
    env = {key: value for key, value in os.environ.items()
           if key not in {"PYTHONPATH", "PYTHONHOME"}}
    env["PYTHONPATH"] = str(Path(root).resolve())
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_regression(root, command=None, timeout=180) -> dict:
    root = Path(root).resolve()
    command = command or [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
    started = time.perf_counter()
    try:
        completed = subprocess.run(command, cwd=root, capture_output=True, text=True,
                                   timeout=timeout, check=False, env=clean_env(root))
        returncode = completed.returncode
        output = (completed.stdout or "") + (completed.stderr or "")
    except subprocess.TimeoutExpired as exc:
        returncode = 124
        output = str(exc)
    duration = round((time.perf_counter() - started) * 1000, 2)
    return {"passed": returncode == 0, "returncode": returncode,
            "duration_ms": duration, "output": output[-12000:], "command": command,
            "root": str(root)}


def compare_candidate(baseline: dict, candidate: dict, slowdown_tolerance: float = 0.10) -> dict:
    """Accept only a passing candidate with no material regression in suite time."""
    reasons = []
    if not baseline.get("passed"):
        reasons.append("baseline_regression_suite_failed")
    if not candidate.get("passed"):
        reasons.append("candidate_regression_suite_failed")
    before = baseline.get("duration_ms")
    after = candidate.get("duration_ms")
    if isinstance(before, (int, float)) and before > 0 and isinstance(after, (int, float)):
        if after > before * (1 + slowdown_tolerance):
            reasons.append("regression_suite_slowdown")
    return {"accepted": not reasons, "reasons": reasons,
            "baseline_duration_ms": before, "candidate_duration_ms": after,
            "duration_delta_ms": round(after - before, 2)
            if isinstance(before, (int, float)) and isinstance(after, (int, float)) else None,
            "slowdown_tolerance": slowdown_tolerance}


def evaluate_candidate(source_root, candidate_root, command=None, timeout=180) -> dict:
    source, candidate = _validate_separate_workspace(source_root, candidate_root)
    baseline = run_regression(source, command, timeout)
    candidate_result = run_regression(candidate, command, timeout)
    return {"baseline": baseline, "candidate": candidate_result,
            "comparison": compare_candidate(baseline, candidate_result)}


def promote_candidate(root, candidate_root, version_id: str) -> dict:
    """Archive an accepted candidate and advance the recovery pointer, not source."""
    root, candidate = _validate_separate_workspace(root, candidate_root)
    allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._"
    if not version_id or version_id in {".", ".."} or any(char not in allowed for char in version_id):
        raise ValueError("version_id must be a simple identifier")
    versions = root / ".arm" / "versions"
    destination = versions / version_id
    if destination.exists():
        raise FileExistsError(destination)
    versions.mkdir(parents=True, exist_ok=True)
    shutil.copytree(candidate, destination, ignore=_ignore)
    pointer = root / ".arm" / "current-version.txt"
    pointer.write_text(version_id + "\n", encoding="utf-8")
    return {"version_id": version_id, "version_path": str(destination),
            "source_checkout_modified": False}


def write_evaluation(root, result, output=None) -> Path:
    root = Path(root).resolve()
    target = Path(output) if output else root / "reports" / "evolution-latest.json"
    if not target.is_absolute():
        target = root / target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target
