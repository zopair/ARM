"""Self-directed development planning and durable task backlog seed."""
from __future__ import annotations
import json
from pathlib import Path

def build_development_plan(architecture: dict, benchmark: dict) -> dict:
    """Build a transparent starter backlog that the coding agent can expand."""
    tasks = []
    for index, finding in enumerate(architecture.get("findings", []), start=1):
        code = finding.get("code", "architecture_review")
        module_name = finding.get("module", "unknown")
        tasks.append({
            "id": f"ARCH-{index:03d}",
            "title": f"Investigate {code} in {module_name}",
            "rationale": finding.get("evidence", finding.get("recommendation", "")),
            "priority": "high" if finding.get("severity") == "high" else "medium",
            "dependencies": [], "status": "pending",
            "acceptance_criteria": [
                "Add focused tests for changed behavior.",
                "Preserve all existing regression tests.",
                "Demonstrate measurable improvement or document why no safe change exists."
            ],
        })
    if not tasks:
        tasks.append({
            "id": "DISC-001",
            "title": "Inspect runtime evidence and identify the next capability gap",
            "rationale": "Static inspection found no architecture issues to prioritize.",
            "priority": "high", "dependencies": [], "status": "pending",
            "acceptance_criteria": ["Record reproducible evidence and a testable improvement objective."]
        })
    tasks.append({
        "id": "CAP-001", "title": "Identify and build missing development tooling",
        "rationale": "ARM must create tools required by its own development plan.",
        "priority": "high", "dependencies": [], "status": "pending",
        "acceptance_criteria": [
            "Identify a concrete tooling gap from repository evidence.",
            "Create a reusable local tool and tests, or record why none is justified."
        ]
    })
    return {
        "schema_version": 1,
        "objective": "Autonomously improve ARM through evidence-led planning, tool creation, and verified execution.",
        "baseline": {key: benchmark.get(key) for key in (
            "tasks_passed", "tasks_total", "architecture_penalty", "median_duration_ms")},
        "tasks": tasks,
        "agent_instructions": [
            "Inspect the full candidate repository before finalizing this backlog.",
            "Add, split, reprioritize, and sequence tasks as evidence requires.",
            "Create missing local tools needed to execute the plan.",
            "Keep dependencies acyclic and acceptance criteria objectively verifiable.",
            "Do not mark tasks complete without test or benchmark evidence."
        ]
    }

def write_development_plan(root, plan: dict) -> Path:
    """Write the seed backlog into the isolated candidate workspace."""
    destination = Path(root) / "development" / "plan.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return destination
