"""Offline, acceptance-based benchmark for ARM's task execution quality."""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from arm.architecture import inspect_architecture
from arm.providers import DryRunProvider
from arm.runner import run_all


class _OfflineSearch:
    wired = True
    enabled = False

    def search(self, need):
        return {"wired": True, "enabled": False, "results": [], "sources": {},
                "reason": "offline benchmark; no external source contacted"}


def _architecture_penalty(report: dict) -> int:
    weights = {"high": 3, "medium": 1, "low": 0}
    return sum(weights.get(item.get("severity"), 1) for item in report.get("findings", []))


def _run_once(source: Path, task_runner=None) -> dict:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="arm-benchmark-") as tmp:
        sandbox = Path(tmp) / "workspace"
        sandbox.mkdir()
        for name in ("arm", "tasks", "fixtures"):
            path = source / name
            if path.exists():
                shutil.copytree(path, sandbox / name,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        library = sandbox / "library"
        library.mkdir()
        (library / "tools").mkdir()
        (library / "manifest.json").write_text('{"version": 1, "tools": []}\n', encoding="utf-8")
        (sandbox / "logs").mkdir()
        if task_runner:
            results = task_runner(sandbox, sandbox / "tasks")
        else:
            script = """import json
from arm.providers import DryRunProvider
from arm.runner import run_all

class OfflineSearch:
    wired = True
    enabled = False
    def search(self, need):
        return {"wired": True, "enabled": False, "results": [], "sources": {},
                "reason": "offline benchmark; no external source contacted"}

results = run_all("tasks", root=".", provider=DryRunProvider(),
                  source_search=OfflineSearch())
print(json.dumps(results))
"""
            env = dict(os.environ)
            env["PYTHONPATH"] = str(sandbox)
            completed = subprocess.run([sys.executable, "-c", script], cwd=sandbox,
                                       env=env, capture_output=True, text=True, timeout=180)
            if completed.returncode:
                raise RuntimeError("candidate benchmark failed to execute: " +
                                   (completed.stderr or completed.stdout)[-4000:])
            results = json.loads(completed.stdout)
        records_path = sandbox / "logs" / "attempts.jsonl"
        records = []
        if records_path.exists():
            records = [json.loads(line) for line in records_path.read_text(encoding="utf-8").splitlines()
                       if line.strip()]
        passed = sum(item.get("status") == "done" for item in results)
        total = len(results)
        reused = sum(item.get("source") == "library" for item in results)
        built = sum(item.get("source") == "built" for item in results)
        return {"tasks_total": total, "tasks_passed": passed, "exact_matches": passed,
                "success_rate": round(passed / total, 4) if total else 0.0,
                "reuse_rate": round(reused / total, 4) if total else 0.0,
                "reused_tasks": reused, "built_tasks": built,
                "model_calls": sum(int(item.get("model_calls") or 0) for item in records
                                   if item.get("step") == "attempt"),
                "duration_ms": round((time.perf_counter() - started) * 1000, 2)}


def run_benchmark(root, task_runner=None, repetitions: int = 3) -> dict:
    """Run clean offline seed trials repeatedly and report median wall time."""
    source = Path(root).resolve()
    if repetitions < 1 or repetitions > 10:
        raise ValueError("repetitions must be between 1 and 10")
    trials = [_run_once(source, task_runner) for _ in range(repetitions)]
    first = trials[0]
    architecture = inspect_architecture(source)
    return {
        "benchmark_version": 2,
        "repetitions": repetitions,
        "tasks_total": first["tasks_total"],
        "tasks_passed": min(item["tasks_passed"] for item in trials),
        "exact_matches": min(item["exact_matches"] for item in trials),
        "success_rate": min(item["success_rate"] for item in trials),
        "reuse_rate": min(item["reuse_rate"] for item in trials),
        "reused_tasks": min(item["reused_tasks"] for item in trials),
        "built_tasks": max(item["built_tasks"] for item in trials),
        "model_calls": max(item["model_calls"] for item in trials),
        "median_duration_ms": round(statistics.median(item["duration_ms"] for item in trials), 2),
        "architecture_penalty": _architecture_penalty(architecture),
        "architecture_findings": architecture["summary"]["findings"],
        "trial_durations_ms": [item["duration_ms"] for item in trials],
    }


def compare_benchmarks(baseline: dict, candidate: dict) -> dict:
    """Require no acceptance/reuse regression and at least one measured gain."""
    reasons = []
    if baseline.get("tasks_passed", 0) != baseline.get("tasks_total", 0):
        reasons.append("baseline_benchmark_incomplete")
    if candidate.get("tasks_passed", 0) != candidate.get("tasks_total", 0):
        reasons.append("candidate_benchmark_incomplete")
    for field, reason in (("tasks_passed", "task_success_regression"),
                          ("exact_matches", "exact_acceptance_regression")):
        if candidate.get(field, 0) < baseline.get(field, 0):
            reasons.append(reason)
    if candidate.get("reuse_rate", 0) < baseline.get("reuse_rate", 0):
        reasons.append("tool_reuse_regression")
    if candidate.get("architecture_penalty", 0) > baseline.get("architecture_penalty", 0):
        reasons.append("architecture_penalty_increased")
    before, after = baseline.get("median_duration_ms"), candidate.get("median_duration_ms")
    if isinstance(before, (int, float)) and before > 0 and isinstance(after, (int, float)):
        if after > before * 1.10:
            reasons.append("benchmark_runtime_regression")
    improved = (
        candidate.get("architecture_penalty", 0) < baseline.get("architecture_penalty", 0)
        or candidate.get("reuse_rate", 0) > baseline.get("reuse_rate", 0)
        or (isinstance(before, (int, float)) and isinstance(after, (int, float))
            and after < before * 0.90)
    )
    if not improved:
        reasons.append("no_measurable_improvement")
    fields = ("tasks_passed", "exact_matches", "reuse_rate",
              "architecture_penalty", "median_duration_ms")
    return {"accepted": not reasons, "reasons": reasons, "improved": improved,
            "baseline": {key: baseline.get(key) for key in fields},
            "candidate": {key: candidate.get(key) for key in fields}}
