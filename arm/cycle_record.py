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
        entry = {"stage": name, "fields": fields, "skipped": False}
        self.data["stages"].append(entry)
        return entry

    def skip(self, name: str, reason: str) -> dict:
        """Record a stage that did not run, and why.

        A rejected candidate is never archived, so archive and verify do not happen.
        Saying that in the record is different from leaving the stages out: a reader
        can tell a finished cycle with a refusal from a record that stopped halfway.
        """
        if name not in STAGES:
            raise CycleRecordError(f"unknown stage {name!r}; known: {', '.join(STAGES)}")
        entry = {"stage": name, "fields": {}, "skipped": True, "reason": str(reason or "")}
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
    """What a reviewer needs: which stages happened, in order, what was skipped and why.

    ``complete`` means every stage is accounted for — run or explicitly skipped with a
    reason — in order, with a verdict. A record that simply stops is not complete.
    """
    entries = [entry for entry in record.get("stages", []) if isinstance(entry, dict)]
    stages = [entry.get("stage") for entry in entries]
    known = [name for name in stages if name in STAGES]
    missing = [name for name in STAGES if name not in stages]
    skipped = [{"stage": entry.get("stage"), "reason": entry.get("reason") or ""}
               for entry in entries if entry.get("skipped")]
    unexplained = [item["stage"] for item in skipped if not item["reason"].strip()]
    out_of_order = [name for index, name in enumerate(known)
                    if STAGES.index(name) < max((STAGES.index(prior)
                                                 for prior in known[:index]), default=-1)]
    complete = (not missing and not out_of_order and not unexplained
                and record.get("verdict") is not None)
    return {"cycle": record.get("cycle"), "stages": known, "missing": missing,
            "skipped": skipped, "unexplained_skips": unexplained,
            "out_of_order": out_of_order, "complete": complete}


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
    for entry in record.get("stages", []):
        if entry.get("skipped") and not str(entry.get("reason") or "").strip():
            problems.append("stage_skipped_without_a_reason: " + str(entry.get("stage")))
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


def from_result(cycle_id: str, result: dict, prepared: dict | None = None) -> CycleRecord:
    """Build the record from what a cycle actually returned, one-shot or staged.

    The one-shot path used to write only the stages it happened to have in a state
    file, so its records read as records that stopped halfway. Everything needed is
    in the result: the plan it built, the change it made, the evaluation it ran and
    the verdict. A stage is recorded when the evidence for it exists, and skipped
    with a reason when it does not.
    """
    result = result or {}
    prepared = prepared or {}
    reference = result.get("reference") or {}
    record = CycleRecord(cycle_id)
    plan_path = prepared.get("plan_path") or result.get("plan_path")
    record.stage("prepare", baseline=prepared.get("baseline_root") or result.get("baseline"),
                 sha=reference.get("sha"), plan=plan_path,
                 provider=(result.get("proposal") or {}).get("provider"),
                 model=(result.get("proposal") or {}).get("model"),
                 reference_fingerprint=reference.get("fingerprint"))
    plan = result.get("development_plan") or prepared.get("seed_plan") or {}
    record.stage("plan", path=plan_path, tasks=len(plan.get("tasks") or []))
    proposal = result.get("proposal") or {}
    record.stage("evolve", changed=proposal.get("changed_files") or [],
                 slices=proposal.get("slices"), model=proposal.get("model"))
    integrity = result.get("integrity") or {}
    regression = result.get("regression") or {}
    benchmark = result.get("benchmark_comparison") or {}
    record.stage("evaluate", integrity=integrity.get("passed"),
                 regression=(regression.get("comparison") or {}).get("accepted"),
                 benchmark=benchmark.get("accepted"),
                 execution_proof=(result.get("agent_execution") or {}).get("passed"))
    archive = result.get("archive") or {}
    if archive:
        record.stage("archive", archive_id=archive.get("version_id") or archive.get("id"),
                     files=archive.get("files"), fingerprint=archive.get("fingerprint"))
    else:
        record.skip("archive", "candidate rejected: nothing was accepted, so nothing "
                               "was archived")
    restore = result.get("restore") or {}
    if restore:
        record.stage("verify", restored=restore.get("restored"),
                     fingerprint=restore.get("fingerprint"))
    else:
        record.skip("verify", "nothing was archived, so there was nothing to restore")
    record.verdict(result.get("accepted"), result.get("decision_reasons") or [],
                   benchmark=benchmark, tracks=result.get("tracks"),
                   archive=archive.get("version_id") or archive.get("id"),
                   verify=restore or None, evidence_sha=reference.get("sha"))
    return record
