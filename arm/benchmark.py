"""Offline, acceptance-based benchmark for ARM's task execution quality."""
from __future__ import annotations

import shutil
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


def run_benchmark(root, task_runner=None) -> dict:
    """Run the repository's runnable seed tasks in a clean, offline workspace."""
    source = Path(root).resolve()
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
            results = run_all(sandbox / "tasks", root=sandbox, provider=DryRunProvider(),
                              source_search=_OfflineSearch())
        records_path = sandbox / "logs" / "attempts.jsonl"
        records = []
        if records_path.exists():
            import json
            records = [json.loads(line) for line in records_path.read_text(encoding="utf-8").splitlines()
                       if line.strip()]
        passed = sum(item.get("status") == "done" for item in results)
        total = len(results)
        reused = sum(item.get("source") == "library" for item in results)
        built = sum(item.get("source") == "built" for item in results)
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        architecture = inspect_architecture(source)
        return {
            "benchmark_version": 1,
            "tasks_total": total,
            "tasks_passed": passed,
            "exact_matches": passed,
            "success_rate": round(passed / total, 4) if total else 0.0,
            "reuse_rate": round(reused / total, 4) if total else 0.0,
            "reused_tasks": reused,
            "built_tasks": built,
            "model_calls": sum(int(item.get("model_calls") or 0) for item in records
                               if item.get("step") == "attempt"),
            "median_duration_ms": elapsed,
            "architecture_penalty": _architecture_penalty(architecture),
            "architecture_findings": architecture["summary"]["findings"],
        }


def compare_benchmarks(baseline: dict, candidate: dict) -> dict:
    """Require no acceptance/reuse regression and at least one measured gain."""
    reasons = []
    if candidate.get("tasks_passed", 0) < baseline.get("tasks_passed", 0):
        reasons.append("task_success_regression")
    if candidate.get("exact_matches", 0) < baseline.get("exact_matches", 0):
        reasons.append("exact_acceptance_regression")
    if candidate.get("reuse_rate", 0) < baseline.get("reuse_rate", 0):
        reasons.append("tool_reuse_regression")
    if candidate.get("architecture_penalty", 0) > baseline.get("architecture_penalty", 0):
        reasons.append("architecture_penalty_increased")
    before = baseline.get("median_duration_ms")
    after = candidate.get("median_duration_ms")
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
    return {"accepted": not reasons, "reasons": reasons,
            "baseline": {key: baseline.get(key) for key in
                         ("tasks_passed", "exact_matches", "reuse_rate",
                          "architecture_penalty", "median_duration_ms")},
            "candidate": {key: candidate.get(key) for key in
                          ("tasks_passed", "exact_matches", "reuse_rate",
                           "architecture_penalty", "median_duration_ms")},
            "improved": improved}
