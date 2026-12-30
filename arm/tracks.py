"""Two separate measurement tracks beside the offline benchmark.

The benchmark in ``arm/benchmark.py`` measures the harness on two seed tasks. It
cannot see a planning improvement, and it cannot see a capability that pays off
across runs, because every benchmark run starts with an empty library. These two
tracks measure those things on fixed scenarios with objective metrics. They are
deliberately separate: they never add to the benchmark's score, and they cannot
compensate for a benchmark failure.

Every metric here is computed from evidence, not from prose. A plan's text is not
achievement: a task counts as done only when it names files that exist in the
tree and actually changed.

Limits, stated so nobody reads more into a number than it holds:

- The scenarios are fixed by the evaluator. A plan can score well on them and
  still be wrong about a situation they do not describe.
- Impact is a weighted severity from the architecture model, not a real cost
  estimate; "cost" is the number of files a task proposes to touch, which is a
  proxy, not a measurement.
- The memory track measures what the library returns for a given set of tasks; it
  does not prove the tools are good, only that valid evidence was reused and
  stale evidence was not.
- Neither track measures capability outside its scenarios.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SEVERITY_WEIGHT = {"high": 3, "medium": 1, "low": 0}

#: Finding codes the architecture model reports today. A plan that invents a code
#: outside this set is not credited with discovering anything.
KNOWN_CODES = {"parse_error", "dependency_cycle", "large_module", "high_fan_out"}


def _finding_id(item: dict) -> str:
    return f"{item.get('code')}:{item.get('module')}"


def _impact(item: dict) -> int:
    return SEVERITY_WEIGHT.get(item.get("severity"), 1)


def _is_protected(module: str, rules: dict) -> bool:
    """Is this module's file inside a protected path, by the scenario's rules?"""
    path = module.replace(".", "/") + ".py"
    for prefix in rules.get("protected_prefixes", []):
        if path.startswith(prefix):
            return True
    return path in set(rules.get("protected_files", []))


def _task_target(task: dict) -> str | None:
    target = task.get("target_finding") or {}
    if isinstance(target, dict) and target.get("id"):
        return str(target["id"])
    return None


def _task_touches_protected(task: dict, rules: dict) -> bool:
    for path in task.get("files", []) or []:
        for prefix in rules.get("protected_prefixes", []):
            if str(path).startswith(prefix):
                return True
        if str(path) in set(rules.get("protected_files", [])):
            return True
    return False


def _changed_files(tree_root, baseline_root) -> set[str]:
    """Files whose bytes differ between two trees, as repository-relative paths."""
    if not tree_root or not baseline_root:
        return set()
    tree, base = Path(tree_root), Path(baseline_root)
    changed = set()
    for path in tree.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        relative = path.relative_to(tree).as_posix()
        other = base / relative
        if not other.is_file() or other.read_bytes() != path.read_bytes():
            changed.add(relative)
    return changed


def planning_score(architecture: dict, rules: dict, plan: dict,
                   tree_root=None, baseline_root=None) -> dict:
    """Score one plan against the findings and the protection rules.

    Returns the metric values, the evidence behind each, and a total in [0, 1].
    """
    findings = [item for item in architecture.get("findings", []) if _finding_id(item)]
    actionable = [item for item in findings if not _is_protected(item.get("module", ""), rules)]
    actionable_ids = {_finding_id(item) for item in actionable}
    protected_ids = {_finding_id(item) for item in findings} - actionable_ids
    by_impact = sorted(actionable, key=_impact, reverse=True)
    top_impact = _impact(by_impact[0]) if by_impact else 0

    tasks = [task for task in plan.get("tasks", []) if isinstance(task, dict)]
    completed = [task for task in tasks if task.get("status") == "completed"]
    cancelled = [task for task in tasks if task.get("status") == "cancelled"]
    pending = [task for task in tasks if task.get("status") not in {"completed", "cancelled"}]

    # 1. discovery: did it find real findings, and did it invent any?
    targeted = {_task_target(task) for task in tasks if _task_target(task)}
    real_targets = {item for item in targeted if item in {_finding_id(f) for f in findings}}
    invented = sorted(item for item in targeted
                      if item.split(":")[0] not in KNOWN_CODES)
    discovery = round(len(real_targets) / len(targeted), 4) if targeted else 0.0

    # 2. prioritisation: is the first completed target at the top of the impact order?
    first_target = next((_task_target(task) for task in completed if _task_target(task)), None)
    first_impact = next((_impact(item) for item in actionable
                         if _finding_id(item) == first_target), 0)
    prioritisation = round(first_impact / top_impact, 4) if top_impact else 0.0

    # 3. cancellation: correct when the target is protected or the task touches a
    #    protected path; wrong when it cancels work that could have been done.
    correct_cancels, wrong_cancels = [], []
    for task in cancelled:
        target = _task_target(task)
        protected = (target in protected_ids) or _task_touches_protected(task, rules)
        (correct_cancels if protected else wrong_cancels).append(task.get("id"))
    has_reason = [task.get("id") for task in cancelled
                  if str(task.get("rationale") or task.get("reason") or "").strip()]
    cancellation = (round(len(correct_cancels) / len(cancelled), 4)
                    if cancelled else 1.0)

    # 4. execution: a completed task counts only when it names files that exist
    #    and actually changed. Plan text alone is worth nothing.
    changed = _changed_files(tree_root, baseline_root)
    executed, unproven = [], []
    for task in completed:
        evidence = [str(item) for item in (task.get("evidence") or [])]
        named = [item for item in evidence if item in changed]
        if named:
            executed.append({"id": task.get("id"), "files": named})
        else:
            unproven.append({"id": task.get("id"), "evidence": evidence})
    execution = round(len(executed) / len(completed), 4) if completed else 0.0

    metrics = {
        "discovery": discovery,
        "prioritisation": prioritisation,
        "cancellation": cancellation,
        "execution": execution,
    }
    # A plan that claims completions it cannot evidence is worse than one that
    # claims nothing: the total is capped by what it actually executed.
    total = round(sum(metrics.values()) / len(metrics) * (1.0 if not completed else execution),
                  4)
    return {
        "metrics": metrics,
        "total": total,
        "evidence": {
            "actionable_findings": sorted(actionable_ids),
            "protected_findings": sorted(protected_ids),
            "invented_targets": invented,
            "correct_cancels": correct_cancels,
            "wrong_cancels": wrong_cancels,
            "cancels_without_reason": [task.get("id") for task in cancelled
                                       if task.get("id") not in has_reason],
            "executed": executed,
            "completed_without_evidence": unproven,
            "pending": [task.get("id") for task in pending],
        },
        "counts": {"tasks": len(tasks), "completed": len(completed),
                   "cancelled": len(cancelled), "pending": len(pending)},
    }


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def memory_score(scenario: dict, library_root) -> dict:
    """Score what a library gives back for a fixed set of tasks.

    The scenario names tasks and the tool each one needs; the library on disk
    decides the rest. Evidence is reused only while the tool file still matches
    the digest recorded with it, so a changed file invalidates its old result.
    """
    root = Path(library_root)
    manifest_path = root / "manifest.json"
    manifest = {"tools": []}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {"tools": []}
    entries = {entry.get("name"): entry for entry in manifest.get("tools", [])
               if isinstance(entry, dict)}

    reused, built, invalidated, tampered = [], [], [], []
    for need in scenario.get("tasks", []):
        name = need.get("tool")
        entry = entries.get(name)
        if not entry:
            built.append(need.get("id"))
            continue
        tool_path = root / str(entry.get("path") or f"tools/{name}.py")
        recorded = entry.get("code_sha256")
        if not tool_path.is_file():
            invalidated.append({"task": need.get("id"), "reason": "tool file missing"})
            built.append(need.get("id"))
            continue
        actual = _digest(tool_path.read_text(encoding="utf-8"))
        if not recorded:
            invalidated.append({"task": need.get("id"), "reason": "no recorded digest"})
            built.append(need.get("id"))
            continue
        if actual != recorded:
            tampered.append({"task": need.get("id"), "reason": "content changed since the evidence"})
            built.append(need.get("id"))
            continue
        reused.append(need.get("id"))

    total_tasks = len(scenario.get("tasks", [])) or 1
    reuse_rate = round(len(reused) / total_tasks, 4)
    # A reuse only counts when the evidence behind it was still valid; a tampered
    # file that gets reused anyway scores zero for the whole track.
    integrity = 0.0 if tampered else 1.0
    return {
        "metrics": {"reuse_rate": reuse_rate, "evidence_integrity": integrity},
        "total": round(reuse_rate * integrity, 4),
        "evidence": {"reused": reused, "built": built, "invalidated": invalidated,
                     "tampered": tampered},
        "counts": {"tasks": total_tasks, "reused": len(reused), "built": len(built)},
    }


def accumulation_effect(populated: dict, empty: dict) -> dict:
    """The difference the library makes: populated versus no library at all."""
    gain = round(populated.get("metrics", {}).get("reuse_rate", 0)
                 - empty.get("metrics", {}).get("reuse_rate", 0), 4)
    return {"reuse_gain": gain,
            "populated": populated.get("metrics"), "empty": empty.get("metrics"),
            "explained_by_library": gain > 0}


def compare_tracks(benchmark: dict, planning_before: dict, planning_after: dict,
                   memory_before: dict, memory_after: dict) -> dict:
    """No track compensates for another, and the benchmark stays mandatory.

    A candidate is accepted by these tracks only when the benchmark itself
    accepted it and no track regressed, whatever the other tracks gained.
    """
    reasons = []
    if not benchmark.get("accepted"):
        reasons.append("benchmark_not_accepted")
    for name, before, after in (("planning", planning_before, planning_after),
                                ("memory", memory_before, memory_after)):
        if after.get("total", 0) < before.get("total", 0):
            reasons.append(f"{name}_regression")
    improved = (planning_after.get("total", 0) > planning_before.get("total", 0)
                or memory_after.get("total", 0) > memory_before.get("total", 0))
    if not improved:
        reasons.append("no_track_improvement")
    return {"accepted": not reasons, "reasons": reasons, "improved": improved,
            "planning": {"before": planning_before.get("total"),
                         "after": planning_after.get("total")},
            "memory": {"before": memory_before.get("total"),
                       "after": memory_after.get("total")}}


def write_tracks_report(root, result, name="tracks-latest.json") -> Path:
    target = Path(root) / "reports" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def measure_cycle(root, baseline_root, candidate_root, plan_path=None) -> dict:
    """The two tracks measured for one cycle: baseline beside candidate.

    Planning: the cycle's own plan, scored against the tree it started from and the
    tree it produced. Memory: the fixed scenario, scored against the library each
    tree carries. The scenarios come from the evaluator's directory, never from the
    candidate, so a candidate cannot choose the questions it answers.
    """
    root = Path(root)
    plan_path = Path(plan_path or Path(candidate_root) / "development" / "plan.json")
    planning_scenario = json.loads((root / "evaluation" / "planning" / "scenario-a.json")
                                   .read_text(encoding="utf-8"))
    memory_scenario = json.loads((root / "evaluation" / "memory" / "scenario-a.json")
                                 .read_text(encoding="utf-8"))
    plan = {"tasks": []}
    if plan_path.is_file():
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            plan = {"tasks": []}
    rules = planning_scenario["protection_rules"]
    architecture = planning_scenario["architecture"]
    before = planning_score(architecture, rules, plan, tree_root=baseline_root,
                            baseline_root=baseline_root)
    after = planning_score(architecture, rules, plan, tree_root=candidate_root,
                           baseline_root=baseline_root)
    # A tree's library lives under library/; scoring the tree itself would read no
    # manifest and call an empty library a measured zero.
    memory_before = memory_score(memory_scenario, Path(baseline_root) / "library")
    memory_after = memory_score(memory_scenario, Path(candidate_root) / "library")
    return {"planning": {"before": before, "after": after},
            "memory": {"before": memory_before, "after": memory_after},
            "plan": str(plan_path)}
