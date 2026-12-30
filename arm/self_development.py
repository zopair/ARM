"""Controlled source-level self-development orchestration and prompt contract."""
from __future__ import annotations

import json
from pathlib import Path

from arm.architecture import inspect_architecture
from arm.benchmark import compare_benchmarks, run_benchmark
from arm.evolution import (compare_candidate, create_candidate, promote_candidate,
                           run_regression, write_evaluation)
from arm.development_plan import build_development_plan, write_development_plan


def build_evolution_prompt(architecture: dict, benchmark: dict) -> str:
    """Ask a coding agent for a small, evidence-led multi-file ARM improvement."""
    return "\n".join([
        "You are ARM's source-evolution worker operating inside an isolated candidate checkout.",
        "Inspect the actual repository source, tests, architecture model, and benchmark evidence.",
        "First inspect the full candidate, then create and own a prioritized development",
        "backlog with dependencies and verifiable acceptance criteria. Revise and expand it",
        "as evidence requires; execute the highest-value safe tasks autonomously.",
        "You may create any helper tools, analyzers, scripts, modules, or test utilities",
        "needed to execute your plan. Add regression tests for every new behavior.",
        "never edit or delete existing tests or the evaluation/gate implementation.",
        "",
        "Hard constraints:",
        "- Edit files only inside this candidate checkout.",
        "- Do not edit .git, .arm, logs, generated reports, secrets, or user data.",
        "- Store your self-authored machine-readable backlog at development/plan.json.",
        "- Tasks require id, title, rationale, priority, dependencies, status, and",
        "  objectively verifiable acceptance criteria. Complete only with evidence.",
        "- For this proof cycle, identify one concrete missing capability and create",
        "  one reusable local tool under arm/agent_tools/; there is no fixed tool inventory.",
        "- Add a NEW test file under tests/ that exercises the tool real behavior.",
        "- Record the new tool and test paths as task evidence; do not claim tests ran.",
        "- ARM will independently run the complete candidate test suite and record results.",
        "- Revise the seed plan with your own tasks, dependencies, priorities, and criteria.",
        "- Keep generated tools local/offline and avoid external side effects.",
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
    seed_plan = build_development_plan(baseline_architecture, baseline_benchmark)
    candidate = create_candidate(baseline_root, candidate_path)
    candidate_architecture = inspect_architecture(candidate)
    plan_path = write_development_plan(candidate, seed_plan)
    prompt = (build_evolution_prompt(candidate_architecture, baseline_benchmark)
              + "\n\nSeed backlog (revise, expand, sequence, and execute it):\n"
              + json.dumps(seed_plan, ensure_ascii=False, indent=2))
    if not hasattr(provider, "evolve_architecture"):
        raise RuntimeError(f"provider {provider.name} cannot evolve ARM source")
    proposal = provider.evolve_architecture(candidate, prompt)
    integrity_violations = validate_candidate_integrity(baseline_root, candidate)
    agent_execution = _inspect_agent_execution(candidate, baseline_root, seed_plan)
    regression = {
        "baseline": run_regression(baseline_root, timeout=timeout),
        "candidate": run_regression(candidate, timeout=timeout),
    }
    regression["comparison"] = compare_candidate(regression["baseline"], regression["candidate"])
    candidate_benchmark = run_benchmark(candidate)
    benchmark_comparison = compare_benchmarks(baseline_benchmark, candidate_benchmark)
    accepted = (not integrity_violations and agent_execution["passed"]
                and regression["comparison"]["accepted"] and benchmark_comparison["accepted"])
    result = {
        "baseline_architecture": baseline_architecture,
        "candidate_architecture": inspect_architecture(candidate),
        "baseline_benchmark": baseline_benchmark,
        "candidate_benchmark": candidate_benchmark,
        "regression": regression,
        "benchmark_comparison": benchmark_comparison,
        "proposal": proposal,
        "agent_execution": agent_execution,
        "development_plan": {"seed": seed_plan, "path": str(plan_path),
                             "agent_plan_exists": (candidate / "development" / "plan.json").is_file(),
                             "agent_plan_modified": agent_execution["plan_modified"]},
        "created_tools": sorted(path.relative_to(candidate).as_posix()
                                for path in (candidate / "arm").rglob("*.py")
                                if "agent_tools" in path.parts and path.is_file()),
        "integrity": {"passed": not integrity_violations, "violations": integrity_violations},
        "accepted": accepted,
    }
    if accepted:
        result["archive"] = promote_candidate(root, candidate, version_id)
    else:
        result["rejection_reasons"] = (
            (["protected_file_modified"] if integrity_violations else [])
            + ([] if agent_execution["passed"] else ["autonomous_plan_tool_and_test_execution_not_proven"])
            + regression["comparison"]["reasons"] + benchmark_comparison["reasons"]
        )
    write_evaluation(root, result, root / "reports" / f"self-improvement-{version_id}.json")
    return result


def _inspect_agent_execution(candidate_root: Path, baseline_root: Path, seed_plan: dict) -> dict:
    """Require visible self-authorship, completed work, and a tested new tool."""
    plan_path = Path(candidate_root) / "development" / "plan.json"
    try:
        agent_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"plan_modified": False, "completed_tasks": [], "created_tools": [],
                "new_test_files": [], "passed": False}

    plan_modified = agent_plan != seed_plan
    tasks = agent_plan.get("tasks", []) if isinstance(agent_plan, dict) else []
    completed = [
        task for task in tasks
        if isinstance(task, dict) and task.get("status") == "completed"
        and task.get("evidence")
    ]
    candidate = Path(candidate_root)
    tools = sorted(
        path.relative_to(candidate).as_posix()
        for path in (candidate / "arm" / "agent_tools").rglob("*.py")
        if path.is_file() and path.name != "__init__.py"
    ) if (candidate / "arm" / "agent_tools").is_dir() else []
    baseline_tests = {
        path.relative_to(Path(baseline_root)).as_posix()
        for path in (Path(baseline_root) / "tests").rglob("test_*.py")
        if path.is_file()
    }
    new_tests = sorted(
        relative for relative in (
            path.relative_to(candidate).as_posix()
            for path in (candidate / "tests").rglob("test_*.py")
            if path.is_file()
        )
        if relative not in baseline_tests
    )
    # Existing tests are protected by the integrity check. A test file absent
    # from the baseline is therefore an agent-created test.
    passed = bool(plan_modified and completed and tools and new_tests)
    return {
        "plan_modified": plan_modified,
        "completed_tasks": completed,
        "created_tools": tools,
        "new_test_files": new_tests,
        "passed": passed,
    }
