"""Offline, acceptance-based benchmark for ARM's task execution quality.

Scope, stated plainly: this benchmark runs only the dry-run seed tasks in
``tasks/`` (two of them) on a copy of the tree, three times, and reports the
worst run of each number. It measures that the harness still accepts the seed
tasks, that their outputs are still byte-exact, how often a tool is reused, how
many model calls were made and how long it took, plus a static architecture
penalty. It cannot measure general task capability, the ten trial tasks (they
need a model provider), or real-world robustness, and it does not claim to.
"""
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

from arm.architecture import inspect_architecture, reference_architecture


class _OfflineSearch:
    wired = True
    enabled = False

    def search(self, need):
        return {"wired": True, "enabled": False, "results": [], "sources": {},
                "reason": "offline benchmark; no external source contacted"}


def _architecture_penalty(report: dict) -> int:
    weights = {"high": 3, "medium": 1, "low": 0}
    return sum(weights.get(item.get("severity"), 1) for item in report.get("findings", []))


def _finding_identity(item: dict) -> str | None:
    """Stable identity for one named static architecture finding."""
    code, module = item.get("code"), item.get("module")
    if not isinstance(code, str) or not isinstance(module, str):
        return None
    return f"{code}:{module}"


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
        # An exact match is its own signal, taken from the task result the
        # harness produced (byte-for-byte acceptance), never inferred from the
        # pass count: a task can be done without being exact, and the benchmark
        # has to show that difference instead of reporting one number twice.
        exact = sum(1 for item in results
                    if (item.get("meta") or {}).get("exact_match") is True
                    or item.get("exact_match") is True)
        total = len(results)
        reused = sum(item.get("source") == "library" for item in results)
        built = sum(item.get("source") == "built" for item in results)
        return {"tasks_total": total, "tasks_passed": passed, "exact_matches": exact,
                "success_rate": round(passed / total, 4) if total else 0.0,
                "exact_match_rate": round(exact / total, 4) if total else 0.0,
                "reuse_rate": round(reused / total, 4) if total else 0.0,
                "reused_tasks": reused, "built_tasks": built,
                "model_calls": sum(int(item.get("model_calls") or 0) for item in records
                                   if item.get("step") == "attempt"),
                "duration_ms": round((time.perf_counter() - started) * 1000, 2)}


def run_benchmark(root, task_runner=None, repetitions: int = 3, detector_root=None) -> dict:
    """Run clean offline seed trials repeatedly and report median wall time.

    ``detector_root`` names the tree whose architecture detector measures this
    one. The evaluation passes the baseline, so a candidate's own detector never
    decides what its own tree is measured to contain.
    """
    source = Path(root).resolve()
    if repetitions < 1 or repetitions > 10:
        raise ValueError("repetitions must be between 1 and 10")
    trials = [_run_once(source, task_runner) for _ in range(repetitions)]
    first = trials[0]
    if detector_root is not None and Path(detector_root).resolve() != source:
        architecture = reference_architecture(detector_root, source)
    else:
        architecture = inspect_architecture(source)
    return {
        "benchmark_version": 2,
        "repetitions": repetitions,
        "tasks_total": first["tasks_total"],
        "tasks_passed": min(item["tasks_passed"] for item in trials),
        "exact_matches": min(item["exact_matches"] for item in trials),
        "success_rate": min(item["success_rate"] for item in trials),
        "exact_match_rate": min(item["exact_match_rate"] for item in trials),
        "reuse_rate": min(item["reuse_rate"] for item in trials),
        "reused_tasks": min(item["reused_tasks"] for item in trials),
        "built_tasks": max(item["built_tasks"] for item in trials),
        "model_calls": max(item["model_calls"] for item in trials),
        "median_duration_ms": round(statistics.median(item["duration_ms"] for item in trials), 2),
        "architecture_penalty": _architecture_penalty(architecture),
        "architecture_findings": architecture["summary"]["findings"],
        "architecture_findings_detail": [
            {"id": _finding_identity(item), "code": item.get("code"),
             "module": item.get("module"), "severity": item.get("severity")}
            for item in architecture.get("findings", [])
            if _finding_identity(item) is not None
        ],
        "trial_durations_ms": [item["duration_ms"] for item in trials],
        "scope": {
            "task_files": sorted(path.name for path in (source / "tasks").glob("*.task.json")),
            "statement": ("dry-run seed tasks only: regression safety, byte-exact acceptance, "
                          "tool reuse, model calls and suite time. Not a measure of general "
                          "task capability."),
            "cannot_measure": [
                "general task capability outside the two seed tasks",
                "the ten trial tasks under tasks/trials (they need a model provider)",
                "real-world robustness, latency against a live model, or output quality",
            ],
        },
    }


def run_benchmark_pair(baseline_root, candidate_root, rounds: int = 3,
                       task_runner=None) -> dict:
    """Measure both trees in one window, interleaved, so drift hits both equally.

    The prepare stage measures the baseline once, minutes before the candidate
    exists. Comparing that number with a candidate measured later on a shared
    machine reports the machine's mood, not the candidate: a 646 ms baseline and a
    797 ms candidate were the same speed measured back to back. Here every round
    runs one sample of each tree, and the order flips each round so neither tree
    always runs first.
    """
    baseline = Path(baseline_root).resolve()
    candidate = Path(candidate_root).resolve()
    if rounds < 1 or rounds > 10:
        raise ValueError("rounds must be between 1 and 10")
    samples = {"baseline": [], "candidate": []}
    order = []
    for index in range(rounds):
        pair = (("baseline", baseline), ("candidate", candidate))
        if index % 2:
            pair = tuple(reversed(pair))
        for label, root in pair:
            samples[label].append(_run_once(root, task_runner))
            order.append(label)
    reports = {"baseline": inspect_architecture(baseline),
               "candidate": reference_architecture(baseline, candidate)}
    label_root = {"baseline": baseline, "candidate": candidate}

    def summarise(label: str) -> dict:
        runs = samples[label]
        architecture = reports[label]
        durations = [item["duration_ms"] for item in runs]
        return {
            "benchmark_version": 3,
            "repetitions": rounds,
            "tasks_total": runs[0]["tasks_total"],
            "tasks_passed": min(item["tasks_passed"] for item in runs),
            "exact_matches": min(item["exact_matches"] for item in runs),
            "success_rate": min(item["success_rate"] for item in runs),
            "exact_match_rate": min(item["exact_match_rate"] for item in runs),
            "reuse_rate": min(item["reuse_rate"] for item in runs),
            "reused_tasks": min(item["reused_tasks"] for item in runs),
            "built_tasks": max(item["built_tasks"] for item in runs),
            "model_calls": max(item["model_calls"] for item in runs),
            "median_duration_ms": round(statistics.median(durations), 2),
            "duration_spread_ms": [min(durations), max(durations)],
            "trial_durations_ms": durations,
            "architecture_penalty": _architecture_penalty(architecture),
            "architecture_findings": architecture["summary"]["findings"],
            "architecture_findings_detail": [
                {"id": _finding_identity(item), "code": item.get("code"),
                 "module": item.get("module"), "severity": item.get("severity")}
                for item in architecture.get("findings", [])
                if _finding_identity(item) is not None
            ],
            "scope": {
                "task_files": sorted(path.name for path in (label_root[label] / "tasks").glob("*.task.json")),
                "statement": ("dry-run seed tasks only: regression safety, byte-exact acceptance, "
                              "tool reuse, model calls and suite time. Not a measure of general "
                              "task capability."),
                "cannot_measure": [
                    "general task capability outside the two seed tasks",
                    "the ten trial tasks under tasks/trials (they need a model provider)",
                    "real-world robustness, latency against a live model, or output quality",
                ],
            },
        }

    return {
        "rounds": rounds,
        "order": order,
        "samples": {label: [item["duration_ms"] for item in runs] for label, runs in samples.items()},
        "same_window": True,
        "baseline": summarise("baseline"),
        "candidate": summarise("candidate"),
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
    # A timing gain only counts when it beats the fastest run the baseline
    # itself produced. Wall time on one machine varies by tens of percent
    # between repetitions, so 10% under the median proves nothing on its own.
    baseline_trials = [value for value in (baseline.get("trial_durations_ms") or [])
                       if isinstance(value, (int, float))]
    faster_than_baseline_spread = bool(
        baseline_trials and isinstance(after, (int, float)) and after < min(baseline_trials))
    baseline_details = baseline.get("architecture_findings_detail")
    candidate_details = candidate.get("architecture_findings_detail")
    has_named_findings = isinstance(baseline_details, list) and isinstance(candidate_details, list)
    baseline_ids = {
        item.get("id") for item in (baseline_details or [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    candidate_ids = {
        item.get("id") for item in (candidate_details or [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    resolved_findings = sorted(baseline_ids - candidate_ids)
    introduced_findings = sorted(candidate_ids - baseline_ids)
    # A defect that disappears must not pay for a defect that appears: any new
    # named finding is a rejection on its own, whatever the weighted penalty
    # says. Without this a heavy finding resolved and a lighter one introduced
    # lowers the penalty while leaving the tree worse, and a timing gain alone
    # would carry that candidate through.
    if introduced_findings:
        reasons.append("introduced_architecture_findings")
    structural_improvement = bool(
        has_named_findings and resolved_findings and not introduced_findings
        and candidate.get("architecture_penalty", 0)
        <= baseline.get("architecture_penalty", 0)
    )
    # Older synthetic callers without named finding details retain the legacy
    # penalty comparison. Real benchmark runs always provide named details.
    legacy_architecture_improvement = (
        not has_named_findings
        and candidate.get("architecture_penalty", 0) < baseline.get("architecture_penalty", 0)
    )
    improved = (
        structural_improvement or legacy_architecture_improvement
        or candidate.get("reuse_rate", 0) > baseline.get("reuse_rate", 0)
        or (isinstance(before, (int, float)) and isinstance(after, (int, float))
            and after < before * 0.90 and faster_than_baseline_spread)
    )
    if not improved:
        reasons.append("no_measurable_improvement")
    fields = ("tasks_passed", "exact_matches", "reuse_rate",
              "architecture_penalty", "median_duration_ms")
    return {"accepted": not reasons, "reasons": reasons, "improved": improved,
            "structural_improvement": structural_improvement,
            "resolved_architecture_findings": resolved_findings,
            "introduced_architecture_findings": introduced_findings,
            "timing_gain_beats_baseline_spread": faster_than_baseline_spread,
            "baseline": {key: baseline.get(key) for key in fields},
            "candidate": {key: candidate.get(key) for key in fields}}
