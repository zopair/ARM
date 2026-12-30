"""Self-directed development planning and durable task backlog seed."""
from __future__ import annotations

import json
from pathlib import Path

from arm.agent_tools.protected_target_audit import (
    is_protected_finding,
    load_protection_rules,
)


def build_development_plan(architecture: dict, benchmark: dict, root=None) -> dict:
    """Build a structural-first backlog with explicit, measurable target findings.

    Findings whose target module maps to an integrity-protected path are kept
    in the list as cancelled items with the protection reason in their evidence,
    so the seed backlog never asks a candidate to edit a file it cannot touch.
    """
    tasks = []
    rules_root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    rules = load_protection_rules(rules_root)
    priority_order = {
        "parse_error": 0,
        "dependency_cycle": 1,
        "large_module": 2,
        "high_fan_out": 3,
    }
    findings = sorted(
        architecture.get("findings", []),
        key=lambda item: (
            priority_order.get(item.get("code"), 4),
            item.get("module", "unknown"),
        ),
    )
    for index, finding in enumerate(findings, start=1):
        code = finding.get("code", "architecture_review")
        module_name = finding.get("module", "unknown")
        finding_id = f"{code}:{module_name}"
        protected, protected_paths = is_protected_finding(finding, architecture, rules)
        task = {
            "id": f"ARCH-{index:03d}",
            "title": f"Resolve {code} in {module_name}",
            "target_finding": {
                "id": finding_id,
                "code": code,
                "module": module_name,
                "baseline_evidence": finding.get("evidence", ""),
            },
            "rationale": finding.get("evidence", finding.get("recommendation", "")),
            "priority": (
                "high" if code in {"parse_error", "dependency_cycle", "large_module"}
                else "medium"
            ),
            "dependencies": [],
            "status": "pending",
            "acceptance_criteria": [
                "Add focused tests for the changed behavior.",
                f"Remove the named finding {finding_id} from the candidate architecture report.",
                "Do not introduce a new architecture finding; keep architecture penalty no higher than baseline.",
                "Preserve all existing regression tests.",
            ],
        }
        if protected:
            reason = (
                f"Blocked: {finding_id} targets protected path "
                + ", ".join(protected_paths)
                + "; a candidate may not modify it."
            )
            task["status"] = "cancelled"
            task["rationale"] = reason
            task["cancelled_reason"] = reason
            task["evidence"] = [reason]
            task["acceptance_criteria"] = [
                "Do not modify the protected target " + ", ".join(protected_paths) + ".",
                "Record the finding as cancelled with the protection reason for the owner.",
            ]
        tasks.append(task)
    if not tasks:
        tasks.append({
            "id": "DISC-001",
            "title": "Inspect runtime evidence and identify the next capability gap",
            "rationale": "Static inspection found no architecture issues to prioritize.",
            "priority": "high",
            "dependencies": [],
            "status": "pending",
            "acceptance_criteria": [
                "Record reproducible evidence and a testable improvement objective."
            ],
        })
    first_structural_task = next(
        (task["id"] for task in tasks
         if task["id"].startswith("ARCH-") and task["status"] == "pending"),
        None,
    )
    tasks.append({
        "id": "CAP-001",
        "title": "Identify and build missing development tooling",
        "rationale": "Build helper tooling only after the first named structural improvement is addressed.",
        "priority": "low" if first_structural_task else "medium",
        "dependencies": [first_structural_task] if first_structural_task else [],
        "status": "pending",
        "acceptance_criteria": [
            "Identify a concrete tooling gap from repository evidence.",
            "Create a reusable local tool and tests, or record why none is justified.",
            "Do not substitute tool creation for the named structural improvement.",
        ],
    })
    return {
        "schema_version": 1,
        "objective": "Autonomously improve ARM through evidence-led planning, structural refactoring, tool creation, and verified execution.",
        "baseline": {
            key: benchmark.get(key)
            for key in (
                "tasks_passed",
                "tasks_total",
                "architecture_penalty",
                "median_duration_ms",
            )
        },
        "tasks": tasks,
        "agent_instructions": [
            "This list is evidence, not an assignment: keep what the evidence supports,",
            "rewrite it in your own words, split it, reorder it, or replace it.",
            "You decide which defect to fix and which tools you need; no task order is imposed.",
            "A structural change is only accepted when a named finding disappears from the",
            "candidate's architecture report, no new finding appears, and the operational",
            "import probe shows the defect is really gone, not just moved in the graph.",
            "Keep dependencies acyclic and acceptance criteria objectively verifiable.",
            "Do not mark tasks complete without test or benchmark evidence.",
        ],
    }


def write_development_plan(root, plan: dict) -> Path:
    """Write the seed backlog into the isolated candidate workspace."""
    destination = Path(root) / "development" / "plan.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(plan, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return destination
