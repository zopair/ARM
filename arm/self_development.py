"""Controlled source-level self-development orchestration and prompt contract."""
from __future__ import annotations

import json
from pathlib import Path

from arm.architecture import inspect_architecture
from arm.benchmark import compare_benchmarks, run_benchmark
from arm.evolution import (compare_candidate, create_candidate, promote_candidate,
                           run_regression, write_evaluation)


def build_evolution_prompt(architecture: dict, benchmark: dict) -> str:
    """Ask a coding agent for a small, evidence-led multi-file ARM improvement."""
    return "\n".join([
        "You are ARM's source-evolution worker operating inside an isolated candidate checkout.",
        "Inspect the actual repository source, tests, architecture model, and benchmark evidence.",
        "Make one cohesive, minimal multi-file change to improve ARM's own architecture or",
        "measurable execution quality. Add new regression tests for the behavior changed;",
        "never edit or delete existing tests or the evaluation/gate implementation.",
        "",
        "Hard constraints:",
        "- Edit files only inside this candidate checkout.",
        "- Do not edit .git, .arm, logs, generated reports, secrets, or user data.",
        "- Do not modify existing tests, CI workflows, benchmark/evolution code, CLI, sandbox,",
        "  promotion gates, or this self-development provider; these are integrity-protected.",
        "- Do not add paid services, runtime dependencies, network requirements, or credentials.",
        "- Preserve Python 3.10 compatibility and the existing provider abstraction.",
        "- Do not weaken acceptance criteria, tests, lint, Bandit, isolation, or regression gates.",
        "- Do not fabricate benchmark results or claim a test was run.",
        "- Prefer removing a demonstrated bottleneck or coupling over cosmetic refactoring.",
        "- If evidence does not justify a safe improvement, make no changes and explain why.",
        "- Do not modify documentation to claim capabilities not implemented.",
        "",
        "Architecture evidence (static source inspection; not a runtime call graph):",
        json.dumps(architecture, ensure_ascii=False, indent=2)[:18000],
        "",
        "Baseline acceptance benchmark (offline seed tasks):",
        json.dumps(benchmark, ensure_ascii=False, indent=2)[:8000],
        "",
        "Required output:",
        "1. Apply the smallest defensible source and test changes directly in this workspace.",
        "2. Ensure tests encode the intended behavior and prevent regressions.",
        "3. End with a concise summary of changed files, rationale, and any remaining uncertainty.",
        "Do not claim improvement; ARM's independent regression and benchmark gates decide that.",
    ])


PROTECTED_FILES = {
    "arm/benchmark.py", "arm/evolution.py", "arm/self_development.py",
    "arm/providers/opencode.py", "arm/gates.py", "arm/sandbox.py", "arm/cli.py",
    "requirements-dev.txt",
}


def validate_candidate_integrity(source_root, candidate_root) -> list[str]:
    """Reject edits to the evaluator, safety gates, CI, or pre-existing tests."""
    source, candidate = Path(source_root).resolve(), Path(candidate_root).resolve()
    violations = []
    protected_prefixes = ("tests/", ".github/workflows/")
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source).as_posix()
        protected = relative in PROTECTED_FILES or relative.startswith(protected_prefixes)
        if not protected:
            continue
        target = candidate / relative
        if not target.is_file():
            violations.append(f"deleted protected file: {relative}")
        elif path.read_bytes() != target.read_bytes():
            violations.append(f"modified protected file: {relative}")
    return violations


def self_improve(root, candidate_path, version_id, provider, timeout=180,
                 baseline_root=None) -> dict:
    """Run one full source-evolution cycle; archive only measured improvements."""
    root = Path(root).resolve()
    baseline_root = Path(baseline_root).resolve() if baseline_root else root
    if not baseline_root.is_dir():
        raise FileNotFoundError(baseline_root)
    baseline_architecture = inspect_architecture(baseline_root)
    baseline_benchmark = run_benchmark(baseline_root)
    candidate = create_candidate(baseline_root, candidate_path)
    candidate_architecture = inspect_architecture(candidate)
    prompt = build_evolution_prompt(candidate_architecture, baseline_benchmark)
    if not hasattr(provider, "evolve_architecture"):
        raise RuntimeError(f"provider {provider.name} cannot evolve ARM source")
    proposal = provider.evolve_architecture(candidate, prompt)
    integrity_violations = validate_candidate_integrity(baseline_root, candidate)
    regression = {
        "baseline": run_regression(baseline_root, timeout=timeout),
        "candidate": run_regression(candidate, timeout=timeout),
    }
    regression["comparison"] = compare_candidate(regression["baseline"], regression["candidate"])
    candidate_benchmark = run_benchmark(candidate)
    benchmark_comparison = compare_benchmarks(baseline_benchmark, candidate_benchmark)
    accepted = (not integrity_violations and regression["comparison"]["accepted"]
                and benchmark_comparison["accepted"])
    result = {
        "baseline_architecture": baseline_architecture,
        "candidate_architecture": inspect_architecture(candidate),
        "baseline_benchmark": baseline_benchmark,
        "candidate_benchmark": candidate_benchmark,
        "regression": regression,
        "benchmark_comparison": benchmark_comparison,
        "proposal": proposal,
        "integrity": {"passed": not integrity_violations, "violations": integrity_violations},
        "accepted": accepted,
    }
    if accepted:
        result["archive"] = promote_candidate(root, candidate, version_id)
    else:
        result["rejection_reasons"] = (
            (["protected_file_modified"] if integrity_violations else [])
            + regression["comparison"]["reasons"] + benchmark_comparison["reasons"]
        )
    write_evaluation(root, result, root / "reports" / f"self-improvement-{version_id}.json")
    return result
