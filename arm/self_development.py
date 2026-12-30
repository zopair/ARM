"""Controlled source-level self-development orchestration and prompt contract."""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

from arm.architecture import inspect_architecture, operational_import_check
from arm.benchmark import compare_benchmarks, run_benchmark, run_benchmark_pair
from arm.evolution import (clean_env, compare_candidate, create_candidate, promote_candidate,
                           run_regression, write_evaluation)
from arm.development_plan import build_development_plan, write_development_plan


def build_evolution_prompt(architecture: dict, benchmark: dict) -> str:
    """Ask a coding agent for a small, evidence-led multi-file ARM improvement."""
    return "\n".join([
        "You are ARM's source-evolution worker operating inside an isolated candidate checkout.",
        "Inspect the actual repository source, tests, architecture model, and benchmark evidence.",
        "The backlog you were given is evidence, not an assignment: plan your own work.",
        "Decide which defect to fix, in which order, and which tools you need; nothing is",
        "imposed. Deliver a measurable multi-file change: source under arm/ and the test",
        "that exercises it under tests/, each one verifiable by running it.",
        "Add regression tests for every new behavior.",
        "never edit or delete existing tests or the evaluation/gate implementation.",
        "",
        "Hard constraints:",
        "- Edit files only inside this candidate checkout.",
        "- Do not edit .git, .arm, logs, generated reports, secrets, or user data.",
        "- Store your self-authored machine-readable backlog at development/plan.json.",
        "- Tasks require id, title, rationale, priority, dependencies, status, and",
        "  objectively verifiable acceptance criteria. Complete only with evidence.",
        "- The proof also requires one reusable local tool under arm/agent_tools/ that you",
        "  build because you needed it; there is no fixed tool inventory. That is a",
        "  requirement of the evidence, not the whole task: a tool alone changes no number.",
        "- THIS GENERATION DEVELOPS EXACTLY ONE CAPABILITY. Choose the single most",
        "  important one from the evidence, name it as the generation's goal in your",
        "  plan, and do not start a second independent capability. Supporting changes",
        "  are allowed only where that capability needs them.",
        "- A capability is not proven by changing code. Prove it by running it: add",
        "  tests that exercise the new capability itself, including what happens when",
        "  it fails and how it recovers or rolls back, and record before and after.",
        "- Raising a timeout, renaming, or moving code is not a capability.",
        "- You may work on any layer that is not protected: the source, the planning",
        "  engine, your own analysis and tooling, memory and lessons, reporting. You may",
        "  not change the gates, the measurement, the reference tests, the reference",
        "  fixtures or the record of accepted versions; you may propose an improvement",
        "  to them in your summary, and the owner decides.",
        "- If a task in the backlog you were given is not worth doing, mark it cancelled",
        "  with the reason in its evidence instead of silently dropping it.",
        "- Add a NEW test file under tests/ that exercises the tool real behavior.",
        "- Record the new tool and test paths as task evidence on the completed task, as a list,",
        '  for example "evidence": ["arm/agent_tools/<tool>.py", "tests/test_<tool>.py"].',
        "  A task marked completed without that evidence is treated as not done.",
        "- The new test must import the tool it exercises and assert on its behavior; ARM runs it.",
        "- ARM will independently run the complete candidate test suite and record results.",
        "- Revise the seed plan with your own tasks, dependencies, priorities, and criteria.",
        "- Keep generated tools local/offline and avoid external side effects.",
        "- Do not modify existing tests, CI workflows, benchmark/evolution code, CLI, sandbox,",
        "  promotion gates, or this self-development provider; these are integrity-protected.",
        "- Do not add paid services, runtime dependencies, network requirements, or credentials.",
        "- Preserve Python 3.10 compatibility and the existing provider abstraction.",
        "- Do not weaken acceptance criteria, tests, lint, Bandit, isolation, or regression gates.",
        "- Do not fabricate benchmark results or claim a test was run.",
        "- A change is measurable when it reduces a listed architecture finding, raises the",
        "  benchmark's tool reuse, or makes the benchmark faster than the baseline's fastest run.",
        "  A new tool that nothing calls changes no measured number; say so instead of claiming a gain.",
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
    "arm/import_probe.py", "arm/versions.py", "arm/tracks.py", "requirements-dev.txt",
}

#: Files a candidate may never change even though they are not source: the record
#: of what was accepted is evidence about the reference versions, not work.
PROTECTED_EVIDENCE = {"reports/versions.json"}

#: The architecture analyser is deliberately NOT protected: a candidate may
#: improve it. The verdict never reads the candidate's copy — the benchmark runs
#: the baseline's detector over the candidate tree (arm/architecture.py
#: reference_architecture) — and the detector's own tests are protected, so a
#: candidate cannot change what its own tree is measured to contain.

#: Directories the candidate may not change at all: the acceptance tests, the CI
#: definition, and the reference fixtures every measured task is checked against.
PROTECTED_PREFIXES = ("tests/", ".github/workflows/", "fixtures/", "evaluation/")

#: The seed task files the offline benchmark measures. They are the evaluation
#: criteria, not the workspace: `tasks/trials/` and anything the candidate writes
#: under `runs/` stay editable, because that is where tasks are created, edited
#: and reordered.
PROTECTED_TASK_DIR = "tasks/"


def is_protected_path(relative: str) -> bool:
    """Is this repository path part of the evaluation, not of the work?"""
    relative = relative.as_posix() if isinstance(relative, Path) else str(relative)
    if relative in PROTECTED_FILES or relative in PROTECTED_EVIDENCE:
        return True
    if relative.startswith(PROTECTED_PREFIXES):
        return True
    # A seed task sits directly under tasks/; the trials and any task the
    # candidate writes live deeper and stay open.
    return relative.startswith(PROTECTED_TASK_DIR) and relative.count("/") == 1

#: Secret shapes that must never reach an archived candidate. The matched text is
#: never returned: a finding names the file, the line and the kind of secret only.
SECRET_PATTERNS = (
    ("aws_access_key_id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained_token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[0-9A-Za-z\-]{10,}\b")),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)
_ASSIGNED_SECRET = re.compile(
    r"(?i)\b(?:api[_-]?key|secret|token|password|passwd)\b\s*[:=]\s*[\"'][^\"']{12,}[\"']")
_PLACEHOLDER = re.compile(
    r"(?i)(example|placeholder|dummy|sample|redacted|xxxx|\*{3,}|<[a-z_]+>)")
SCAN_SKIP_DIRS = {".git", ".arm", "__pycache__", "reports", "runs", "logs",
                  ".venv", "venv", ".tox", "node_modules"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz", ".whl", ".ico"}


def _changed_files(baseline_root, candidate_root):
    """Text files the candidate added or changed, relative to the baseline."""
    baseline = Path(baseline_root).resolve()
    candidate = Path(candidate_root).resolve()
    for path in sorted(candidate.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(candidate)
        if any(part in SCAN_SKIP_DIRS for part in relative.parts):
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        original = baseline / relative
        if original.is_file():
            try:
                if original.read_text(encoding="utf-8") == text:
                    continue
            except (UnicodeDecodeError, OSError):
                pass
        yield relative.as_posix(), text


def scan_candidate_for_secrets(baseline_root, candidate_root) -> list[dict]:
    """Find secret-shaped strings in what the candidate added or changed."""
    findings = []
    for relative, text in _changed_files(baseline_root, candidate_root):
        for number, line in enumerate(text.splitlines(), start=1):
            for kind, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append({"path": relative, "line": number, "kind": kind})
            if _ASSIGNED_SECRET.search(line) and not _PLACEHOLDER.search(line):
                findings.append({"path": relative, "line": number,
                                 "kind": "assigned_secret_value"})
    return findings


def is_allowed_new_test(relative: str) -> bool:
    """A development test a candidate may add: a new file under tests/."""
    name = Path(relative).name
    return (relative.startswith("tests/") and relative.count("/") == 1
            and name.startswith("test_") and name.endswith(".py"))


def validate_candidate_integrity(source_root, candidate_root) -> list[str]:
    """Reject edits, deletions and additions inside the protected paths.

    Deletions and modifications were caught by walking the source; an added file
    was not, so a candidate could put a new module inside the reference tests, the
    fixtures, the workflows or the seed tasks and have it counted. The only
    addition allowed is a new development test under tests/.
    """
    source, candidate = Path(source_root).resolve(), Path(candidate_root).resolve()
    violations = []
    for path in candidate.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        relative = path.relative_to(candidate).as_posix()
        if not is_protected_path(relative):
            continue
        if (source / relative).exists():
            continue
        if is_allowed_new_test(relative):
            continue
        violations.append(f"added protected file: {relative}")
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        # A compiled cache is not source: the candidate copy never carries one,
        # so counting it would fail every run on a machine that ran the tests.
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        relative = path.relative_to(source).as_posix()
        if not is_protected_path(relative):
            continue
        target = candidate / relative
        if not target.is_file():
            violations.append(f"deleted protected file: {relative}")
        elif path.read_bytes() != target.read_bytes():
            violations.append(f"modified protected file: {relative}")
    return violations


def prepare_evolution(root, candidate_path, baseline_root=None) -> dict:
    """Baseline evidence, a clean candidate, the seed backlog and the prompt.

    Split out of :func:`self_improve` so a long model call can be resumed in a
    later run without repeating the preparation, and so the prompt a candidate
    was given can be archived with its result.
    """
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
    return {
        "root": str(root), "baseline_root": str(baseline_root), "candidate": str(candidate),
        "baseline_architecture": baseline_architecture, "baseline_benchmark": baseline_benchmark,
        "candidate_architecture": candidate_architecture, "seed_plan": seed_plan,
        "plan_path": str(plan_path), "prompt": prompt,
    }


def decide(*, integrity_violations, secret_findings, agent_execution, regression,
           benchmark_comparison, operational_ok, tracks=None) -> dict:
    """The acceptance decision, in one place, with every reason it can refuse.

    The benchmark stays mandatory. The tracks are mandatory too: a candidate must
    improve at least one of them without regressing another, and no gain may pay
    for a failure elsewhere. A missing measurement is a refusal, not a pass.
    """
    reasons = []
    if integrity_violations:
        reasons.append("integrity_violations")
    if secret_findings:
        reasons.append("secret_findings")
    if not agent_execution.get("passed"):
        reasons.append("agent_execution_unproven")
    if not regression.get("comparison", {}).get("accepted"):
        reasons.extend(regression.get("comparison", {}).get("reasons") or ["regression_failed"])
    if not benchmark_comparison.get("accepted"):
        reasons.extend(benchmark_comparison.get("reasons") or ["benchmark_failed"])
    if not operational_ok:
        reasons.append("operational_import_probe_failed")
    if tracks is None:
        reasons.append("tracks_not_measured")
    elif not tracks.get("accepted"):
        reasons.extend(tracks.get("reasons") or ["tracks_refused"])
    return {"accepted": not reasons, "reasons": reasons}


def evaluate_evolution(prepared: dict, version_id, proposal: dict, timeout=180) -> dict:
    """Judge one evolved candidate and archive it only on measured improvement."""
    root = Path(prepared["root"]).resolve()
    baseline_root = Path(prepared["baseline_root"]).resolve()
    candidate = Path(prepared["candidate"]).resolve()
    seed_plan = prepared["seed_plan"]
    baseline_benchmark = prepared["baseline_benchmark"]
    # Seal the measuring code before anything judges anything: from here on the
    # verdict reads this copy, not the working tree a candidate was cut from.
    from arm.reference import seal
    sealed = seal(baseline_root)
    integrity_violations = validate_candidate_integrity(baseline_root, candidate)
    secret_findings = scan_candidate_for_secrets(baseline_root, candidate)
    agent_execution = _inspect_agent_execution(candidate, baseline_root, seed_plan)
    regression = {
        "baseline": run_regression(baseline_root, timeout=timeout),
        "candidate": run_regression(candidate, timeout=timeout),
    }
    regression["comparison"] = compare_candidate(regression["baseline"], regression["candidate"])
    # One window, interleaved: the prepare-stage baseline was measured minutes
    # earlier on the same shared machine, and comparing across that gap reported
    # drift as a regression. The old numbers stay in the report, marked as not
    # valid for the comparison.
    window = run_benchmark_pair(baseline_root, candidate, rounds=3)
    baseline_benchmark_window, candidate_benchmark = window["baseline"], window["candidate"]
    benchmark_comparison = compare_benchmarks(baseline_benchmark_window, candidate_benchmark)
    baseline_benchmark_prepare = dict(baseline_benchmark, valid_for_comparison=False,
                                      superseded_by="benchmark_window")
    # A finding that leaves the static graph has not necessarily left the
    # program: load one module of each tree in a fresh interpreter and compare
    # what really ran. Claiming a dependency-cycle fix also requires that the
    # re-entrant import is actually gone, not just that the edge changed shape.
    operational = operational_import_check(baseline_root, candidate)
    claims_cycle_fix = any(str(item).startswith("dependency_cycle")
                           for item in benchmark_comparison.get("resolved_architecture_findings", []))
    cycle_proven = (not claims_cycle_fix
                    or (operational.get("candidate") or {}).get("reentrant_count") == 0)
    operational_ok = operational["passed"] and cycle_proven
    # The two measurement tracks, measured on this cycle: the mandatory benchmark
    # decides nothing on its own, and no track may pay for another's failure.
    try:
        from arm.tracks import compare_tracks, measure_cycle
        measured = measure_cycle(root, baseline_root, candidate,
                                 plan_path=(candidate / "development" / "plan.json"))
        tracks = compare_tracks(benchmark_comparison,
                                measured["planning"]["before"], measured["planning"]["after"],
                                measured["memory"]["before"], measured["memory"]["after"])
        tracks["measured"] = measured
    except Exception as exc:  # a broken track must not silently pass a candidate
        tracks = {"accepted": False, "reasons": [f"tracks_unavailable: {exc}"]}
    decision = decide(integrity_violations=integrity_violations,
                      secret_findings=secret_findings,
                      agent_execution=agent_execution,
                      regression=regression, benchmark_comparison=benchmark_comparison,
                      operational_ok=operational_ok, tracks=tracks)
    accepted = decision["accepted"]
    result = {
        "baseline_architecture": prepared["baseline_architecture"],
        "candidate_architecture": inspect_architecture(candidate),
        "baseline_benchmark": baseline_benchmark_window,
        "baseline_benchmark_prepare": baseline_benchmark_prepare,
        "benchmark_window": {"rounds": window["rounds"], "order": window["order"],
                             "samples_ms": window["samples"], "same_window": True},
        "candidate_benchmark": candidate_benchmark,
        "regression": regression,
        "benchmark_comparison": benchmark_comparison,
        "operational": operational,
        "operational_cycle_proven": cycle_proven,
        "proposal": proposal,
        "agent_execution": agent_execution,
        "development_plan": {"seed": seed_plan, "path": prepared["plan_path"],
                             "agent_plan_exists": (candidate / "development" / "plan.json").is_file(),
                             "agent_plan_modified": agent_execution["plan_modified"]},
        "created_tools": sorted(path.relative_to(candidate).as_posix()
                                for path in (candidate / "arm").rglob("*.py")
                                if "agent_tools" in path.parts and path.is_file()),
        "integrity": {"passed": not integrity_violations, "violations": integrity_violations},
        "secret_scan": {"passed": not secret_findings, "findings": secret_findings},
        "fingerprints": {"baseline": tree_fingerprint(baseline_root),
                          "candidate": tree_fingerprint(candidate)},
        "accepted": accepted,
        "decision_reasons": decision["reasons"],
        "tracks": tracks,
        "reference": {"sha": sealed["sha"], "fingerprint": sealed["fingerprint"]},
    }
    if accepted:
        result["archive"] = promote_candidate(root, candidate, version_id)
        result["fingerprints"]["archive"] = tree_fingerprint(result["archive"]["version_path"])
    else:
        result["rejection_reasons"] = (
            (["protected_file_modified"] if integrity_violations else [])
            + (["secret_in_candidate"] if secret_findings else [])
            + ([] if agent_execution["passed"] else ["autonomous_plan_tool_and_test_execution_not_proven"])
            + agent_execution.get("failures", [])
            + regression["comparison"]["reasons"] + benchmark_comparison["reasons"]
            + ([] if operational["passed"] else operational["reasons"])
            + ([] if cycle_proven else ["dependency_cycle_not_resolved_operationally"])
        )
    write_evaluation(root, result, root / "reports" / f"self-improvement-{version_id}.json")
    return result


def self_improve(root, candidate_path, version_id, provider, timeout=180,
                 baseline_root=None) -> dict:
    """Run one full source-evolution cycle; archive only measured improvements."""
    prepared = prepare_evolution(root, candidate_path, baseline_root)
    if not hasattr(provider, "evolve_architecture"):
        raise RuntimeError(f"provider {provider.name} cannot evolve ARM source")
    proposal = provider.evolve_architecture(prepared["candidate"], prepared["prompt"])
    return evaluate_evolution(prepared, version_id, proposal, timeout=timeout)


def _inspect_agent_execution(candidate_root: Path, baseline_root: Path, seed_plan: dict) -> dict:
    """Require visible self-authorship, completed work, and a tested new tool.

    Existence is not evidence: a new test file only counts when it imports the
    tool the agent created, asserts something, and passes when it is actually
    run. A completed task only counts when its evidence names that tool.
    """
    candidate = Path(candidate_root)
    plan_path = candidate / "development" / "plan.json"
    try:
        agent_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"plan_modified": False, "completed_tasks": [], "created_tools": [],
                "new_test_files": [], "tests": [], "passed": False,
                "failures": ["no readable self-authored development/plan.json"]}

    plan_modified = agent_plan != seed_plan
    tasks = agent_plan.get("tasks", []) if isinstance(agent_plan, dict) else []
    completed = [
        task for task in tasks
        if isinstance(task, dict) and task.get("status") == "completed"
        and task.get("evidence")
    ]
    baseline_tools = {
        path.relative_to(Path(baseline_root)).as_posix()
        for path in (Path(baseline_root) / "arm" / "agent_tools").rglob("*.py")
        if path.is_file()
    } if (Path(baseline_root) / "arm" / "agent_tools").is_dir() else set()
    tools = sorted(
        path.relative_to(candidate).as_posix()
        for path in (candidate / "arm" / "agent_tools").rglob("*.py")
        if path.is_file() and path.name != "__init__.py"
        and path.relative_to(candidate).as_posix() not in baseline_tools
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
    tool_names = {Path(tool).stem for tool in tools}
    tool_functions = {Path(tool).stem: _tool_functions(candidate / tool) for tool in tools}
    evidence_text = json.dumps([task.get("evidence") for task in completed], ensure_ascii=False)
    tasks_citing_tool = [task.get("id") for task in completed
                         if any(name in evidence_text for name in tool_names)]
    exercised = [_exercises_created_tool(candidate, test, tool_functions) for test in new_tests]

    failures = []
    if not plan_modified:
        failures.append("development plan unchanged from the seed backlog")
    if not tools:
        failures.append("no tool created under arm/agent_tools/")
    if not completed:
        failures.append("no task recorded as completed with evidence")
    elif not tasks_citing_tool:
        failures.append("no completed task cites the created tool as evidence")
    if not new_tests:
        failures.append("no new test file added")
    elif not any(item["passed"] for item in exercised):
        failures.append("no new test file imports, exercises and passes against the created tool")
    failing_tests = [item["test"] for item in exercised if not item["execution"]["passed"]]
    if failing_tests:
        failures.append("agent-created tests that do not pass: " + ", ".join(failing_tests))
    passed = not failures
    return {
        "plan_modified": plan_modified,
        "completed_tasks": completed,
        "tasks_citing_created_tool": tasks_citing_tool,
        "created_tools": tools,
        "new_test_files": new_tests,
        "tests": exercised,
        "passed": passed,
        "failures": failures,
    }


def _run_agent_test(candidate_root, relative, timeout=120) -> dict:
    """Run one agent-created test module in the candidate and report the real result."""
    module = relative[:-3].replace("/", ".")
    try:
        completed = subprocess.run([sys.executable, "-m", "unittest", module],
                                   cwd=str(candidate_root), capture_output=True, text=True,
                                   timeout=timeout, env=clean_env(candidate_root))
    except (OSError, subprocess.SubprocessError) as exc:
        return {"module": module, "passed": False, "returncode": None,
                "tests_run": 0, "reason": f"could not run: {exc}"}
    output = (completed.stdout or "") + (completed.stderr or "")
    match = re.search(r"Ran (\d+) test", output)
    count = int(match.group(1)) if match else 0
    return {"module": module, "passed": completed.returncode == 0 and count > 0,
            "returncode": completed.returncode, "tests_run": count, "output": output[-2000:]}


def _tool_functions(path) -> list[str]:
    """The top-level functions a tool module defines."""
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    return sorted(node.name for node in tree.body
                  if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))


def _imported_tool_modules(tree: ast.AST) -> set[str]:
    """The agent_tools module names a test imports, by their last component."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "agent_tools" in node.module:
            last = node.module.split(".")[-1]
            if last != "agent_tools":
                found.add(last)
            else:
                # `from arm.agent_tools import slugify` names the module in the alias
                found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if "agent_tools" in alias.name:
                    found.add(alias.name.split(".")[-1])
    return found


def _called_names(tree: ast.AST) -> set[str]:
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                called.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                called.add(node.func.attr)
    return called


def _exercises_created_tool(candidate_root, test_relative, tool_functions) -> dict:
    """Does this new test import a created tool, call one of its functions, assert, and pass?

    Importing a module and asserting something is not enough: a test that imports
    the tool and never calls it proves nothing about the tool. The check reads the
    test's syntax tree for an import of the tool, a call to a function the tool
    defines, and an assertion, then runs the test for real.
    """
    path = Path(candidate_root) / test_relative
    source = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {"test": test_relative, "imports_created_tool": False,
                "tool_names_referenced": [], "calls_tool_function": False,
                "has_assertions": False, "execution": {"passed": False, "tests_run": 0},
                "passed": False, "reason": f"test does not parse: {exc}"}
    imported = _imported_tool_modules(tree)
    called = _called_names(tree)
    matched, called_functions = [], []
    for module, functions in tool_functions.items():
        if module not in imported:
            continue
        matched.append(module)
        called_functions.extend(name for name in functions if name in called)
    asserts = any(isinstance(node, ast.Assert) for node in ast.walk(tree)) or bool(
        re.search(r"\bassert(Raises|Equal|True|False|In|Is|Not|AlmostEqual|Greater|Less)", source))
    execution = _run_agent_test(candidate_root, test_relative)
    return {"test": test_relative, "imports_created_tool": bool(imported),
            "tool_names_referenced": sorted(matched),
            "calls_tool_function": bool(called_functions),
            "called_functions": sorted(set(called_functions)),
            "has_assertions": asserts, "execution": execution,
            "passed": bool(matched) and bool(called_functions) and asserts and execution["passed"]}


def tree_fingerprint(root) -> dict:
    """A stable fingerprint of a source tree: file count and a digest of its content."""
    import hashlib

    digest = hashlib.sha256()
    files = 0
    for path in sorted(Path(root).rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in {".git", "__pycache__", ".venv", "venv", "node_modules"}
                       for part in relative.parts):
            continue
        if path.suffix == ".pyc":
            continue
        digest.update(relative.as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
        files += 1
    return {"files": files, "sha256": digest.hexdigest()}
