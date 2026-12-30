"""Structured experience retrieval for future ARM attempts.

Only gate names and validated tool identifiers are carried forward. Raw failure
output is excluded because it can contain task data or secrets.
"""

from __future__ import annotations


def prior_experience(records: list[dict], capability: str, limit: int = 5) -> list[dict]:
    """Return recent distinct gate failures for the same capability."""
    if limit <= 0 or not capability:
        return []

    wanted = str(capability).strip().casefold()
    lessons = []
    seen = set()

    for record in reversed(records):
        if record.get("step") != "gates":
            continue
        if str(record.get("capability") or "").strip().casefold() != wanted:
            continue

        failed = tuple(sorted({
            str(name).strip()
            for name in (record.get("failed") or [])
            if str(name).strip()
        }))
        if not failed:
            continue

        tool = str(record.get("tool") or "unnamed tool")
        key = (tool, failed)
        if key in seen:
            continue
        seen.add(key)
        lessons.append({"tool": tool, "failed_gates": list(failed)})
        if len(lessons) >= limit:
            break

    return lessons
