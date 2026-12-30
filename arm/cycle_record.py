"""One record per cycle, from which the cycle can be replayed.

The attempt log records one line per step of a task. A report records the numbers
of one run. Neither answers the question a reviewer actually has: what happened in
this cycle, in what order, on what evidence, and why was the verdict the verdict.
This writes that as one file.

It also refuses to be flattering. A record that says accepted while its own
benchmark says the candidate failed, or while a track regressed, or while nothing
was archived or restored, is flagged as inconsistent rather than believed.
"""
from __future__ import annotations

import json
from pathlib import Path

#: The stages a complete cycle passes through, in order. A cycle may skip a stage
#: (a rejected candidate is never archived) but it may not invent one.
STAGES = ("prepare", "plan", "evolve", "evaluate", "archive", "verify")


class CycleRecordError(ValueError):
    pass


class CycleRecord:
    def __init__(self, cycle_id: str):
        if not cycle_id:
            raise CycleRecordError("a cycle record needs an id")
        self.cycle_id = cycle_id
        self.data = {"cycle": cycle_id, "stages": [], "verdict": None}

    def stage(self, name: str, **fields) -> dict:
        if name not in STAGES:
            raise CycleRecordError(f"unknown stage {name!r}; known: {', '.join(STAGES)}")
        entry = {"stage": name, "fields": fields}
        self.data["stages"].append(entry)
        return entry

    def verdict(self, accepted: bool, reasons, *, benchmark=None, tracks=None,
                archive=None, verify=None, evidence_sha=None) -> dict:
        self.data["verdict"] = {
            "accepted": bool(accepted),
            "reasons": list(reasons or []),
            "evidence_sha": evidence_sha,
            "benchmark": benchmark,
            "tracks": tracks,
            "archive": archive,
            "verify": verify,
        }
        return self.data["verdict"]

    def to_dict(self) -> dict:
        return json.loads(json.dumps(self.data))

    def write(self, directory) -> Path:
        target = Path(directory) / f"{self.cycle_id}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True,
                                     ensure_ascii=False) + "\n", encoding="utf-8")
        return target


def load(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def replay(record: dict) -> dict:
    """What a reviewer needs: which stages happened, in order, and what is missing."""
    stages = [entry.get("stage") for entry in record.get("stages", [])]
    known = [name for name in stages if name in STAGES]
    missing = [name for name in STAGES if name not in stages]
    out_of_order = [name for index, name in enumerate(known)
                    if STAGES.index(name) < max((STAGES.index(prior)
                                                 for prior in known[:index]), default=-1)]
    return {"cycle": record.get("cycle"), "stages": known, "missing": missing,
            "out_of_order": out_of_order,
            "complete": not missing and not out_of_order and record.get("verdict") is not None}


def inconsistencies(record: dict) -> list[str]:
    """Ways a record can contradict itself. A verdict is only as good as its evidence."""
    problems = []
    verdict = record.get("verdict") or {}
    stages = [entry.get("stage") for entry in record.get("stages", [])]
    duplicates = sorted({name for name in stages if stages.count(name) > 1})
    if duplicates:
        problems.append("stage_recorded_twice: " + ", ".join(duplicates))
    if verdict and verdict.get("accepted"):
        benchmark = verdict.get("benchmark") or {}
        if benchmark.get("accepted") is False:
            problems.append("accepted_while_the_benchmark_rejected")
        tracks = verdict.get("tracks") or {}
        if tracks.get("accepted") is False:
            problems.append("accepted_while_a_track_refused")
        if not verdict.get("archive"):
            problems.append("accepted_without_an_archive")
        if not verdict.get("verify"):
            problems.append("accepted_without_a_restore_check")
        if "verify" not in stages:
            problems.append("accepted_without_a_verify_stage")
    if verdict and not verdict.get("accepted") and not verdict.get("reasons"):
        problems.append("rejected_without_a_reason")
    # Every result has to say which version produced it, and that version has to be
    # the one the record says the cycle ran on.
    recorded = None
    for entry in record.get("stages", []):
        if entry.get("stage") == "prepare":
            recorded = (entry.get("fields") or {}).get("sha") or recorded
    evidence = (verdict or {}).get("evidence_sha")
    if verdict:
        if not evidence:
            problems.append("verdict_without_a_version")
        elif recorded and evidence != recorded:
            problems.append("verdict_from_another_version")
    return problems
