"""Accepted versions: one record per version, restorable and auditable.

An accepted version is a copy of the tree the gates accepted, archived under
``.arm/versions/<id>``, plus a record of what it was accepted on and a
fingerprint of its content. The record is the evidence that the archive has not
changed since; ``verify`` re-hashes every archived version and compares it with
the record, so a hand-edited archive is caught instead of trusted.

Nothing here rewrites an earlier record. ``record`` refuses to replace a version
that is already recorded, because the earlier accepted versions are the
reference points later cycles are measured against.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

LOG_PATH = Path("reports") / "versions.json"


def log_path(root) -> Path:
    return Path(root).resolve() / LOG_PATH


def load(root) -> dict:
    path = log_path(root)
    if not path.is_file():
        return {"schema_version": 1, "versions": []}
    return json.loads(path.read_text(encoding="utf-8"))


def save(root, log: dict) -> Path:
    path = log_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(log, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def record(root, entry: dict) -> dict:
    """Add one accepted version to the record; never replace an existing one."""
    from arm.self_development import tree_fingerprint

    root = Path(root).resolve()
    version_id = entry.get("id")
    if not version_id:
        raise ValueError("a version record needs an id")
    archive = root / ".arm" / "versions" / version_id
    if not archive.is_dir():
        raise FileNotFoundError(archive)
    log = load(root)
    if any(item.get("id") == version_id for item in log["versions"]):
        raise ValueError(f"{version_id} is already recorded and is not rewritten")
    record_entry = dict(entry)
    record_entry["archive"] = str(archive.relative_to(root))
    record_entry["fingerprint"] = tree_fingerprint(archive)
    log["versions"].append(record_entry)
    log["versions"].sort(key=lambda item: item["id"])
    save(root, log)
    return record_entry


def verify(root) -> dict:
    """Re-hash every archived version and compare it with the record."""
    from arm.self_development import tree_fingerprint

    root = Path(root).resolve()
    log = load(root)
    results = []
    for item in log["versions"]:
        version_id = item.get("id")
        archive = root / ".arm" / "versions" / str(version_id)
        if not archive.is_dir():
            results.append({"id": version_id, "ok": False, "reason": "archive missing"})
            continue
        current = tree_fingerprint(archive)
        expected = item.get("fingerprint") or {}
        ok = (current.get("sha256") == expected.get("sha256")
              and current.get("files") == expected.get("files"))
        results.append({"id": version_id, "ok": ok,
                        "expected": expected, "actual": current,
                        "reason": None if ok else "archive does not match its record"})
    return {"versions": len(results), "passed": all(item["ok"] for item in results),
            "results": results}


def restore(root, version_id: str, destination) -> dict:
    """Put an archived version back into a fresh directory and prove it matches.

    Restoring into a new directory rather than over the working tree means a
    restore cannot quietly overwrite work that has not been accepted.
    """
    from arm.self_development import tree_fingerprint

    root = Path(root).resolve()
    archive = root / ".arm" / "versions" / version_id
    target = Path(destination).resolve()
    if not archive.is_dir():
        raise FileNotFoundError(archive)
    if target.exists():
        raise FileExistsError(target)
    shutil.copytree(archive, target)
    restored = tree_fingerprint(target)
    logged = {item.get("id"): item.get("fingerprint") for item in load(root)["versions"]}
    expected = logged.get(version_id) or tree_fingerprint(archive)
    return {"id": version_id, "path": str(target), "fingerprint": restored,
            "matches_record": restored.get("sha256") == (expected or {}).get("sha256")}
