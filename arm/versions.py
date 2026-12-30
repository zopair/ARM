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
import os
import shutil
import subprocess
import tempfile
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
            # A clean clone has no .arm/ archives. A pinned version is verified
            # from its tag instead, so "verified" does not depend on a local copy
            # that only this machine has.
            expected = item.get("fingerprint") or {}
            if item.get("pinned"):
                with tempfile.TemporaryDirectory() as tmp:
                    try:
                        materialised = materialise(root, str(version_id), Path(tmp) / "tree")
                    except Exception as exc:  # noqa: BLE001 - the failure is the finding
                        results.append({"id": version_id, "ok": False,
                                        "source": "tag",
                                        "reason": f"tag could not be read: {exc}"})
                        continue
                current = materialised["fingerprint"]
                ok = (current.get("sha256") == expected.get("sha256")
                      and current.get("files") == expected.get("files"))
                results.append({"id": version_id, "ok": ok, "source": "tag",
                                "expected": expected, "actual": current,
                                "reason": None if ok else "tag content does not match the record"})
                continue
            results.append({"id": version_id, "ok": False, "source": "archive",
                            "reason": "archive missing and the version is not pinned"})
            continue
        current = tree_fingerprint(archive)
        expected = item.get("fingerprint") or {}
        ok = (current.get("sha256") == expected.get("sha256")
              and current.get("files") == expected.get("files"))
        pinned = item.get("pinned")
        if ok and pinned:
            # the tag must carry the same content, or a clean clone gets a
            # different tree than the one that was accepted
            with tempfile.TemporaryDirectory() as tmp:
                materialised = materialise(root, str(version_id), Path(tmp) / "tree")
            ok = (materialised["fingerprint"].get("sha256") == expected.get("sha256"))
        results.append({"id": version_id, "ok": ok, "source": "archive",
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


def _git(root, args, env=None, cwd=None):
    completed = subprocess.run(["git", *args], cwd=str(cwd or root), env=env,
                               capture_output=True, text=True, check=False)
    if completed.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed: "
                           + (completed.stderr or completed.stdout)[-800:])
    return completed.stdout.strip()


def pin(root, version_id: str) -> dict:
    """Make a version retrievable from a clean checkout: a commit and a tag.

    The archive under .arm/ is a local copy and is not in Git. This writes the
    archive's exact content as a commit object and tags it, so anyone who clones
    the repository can get the version back without the archive and without
    trusting a fingerprint alone. An existing pin is never rewritten.
    """
    root = Path(root).resolve()
    archive = root / ".arm" / "versions" / version_id
    if not archive.is_dir():
        raise FileNotFoundError(archive)
    log = load(root)
    entry = next((item for item in log["versions"] if item.get("id") == version_id), None)
    if entry is None:
        raise KeyError(f"{version_id} is not recorded; record it before pinning it")
    if entry.get("pinned"):
        return {"id": version_id, "already_pinned": True, **entry["pinned"]}
    tag = f"arm-{version_id}"
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env["GIT_DIR"] = str(root / ".git")
        env["GIT_WORK_TREE"] = str(archive)
        env["GIT_INDEX_FILE"] = str(Path(tmp) / "index")
        _git(root, ["add", "-A", "."], env=env, cwd=archive)
        tree = _git(root, ["write-tree"], env=env, cwd=archive)
    # A runner has no git identity; give the commit one so pinning works anywhere
    # without touching anyone's global configuration.
    identity = dict(os.environ)
    identity.update({"GIT_AUTHOR_NAME": "ARM version pin",
                     "GIT_AUTHOR_EMAIL": "arm-versions@localhost",
                     "GIT_COMMITTER_NAME": "ARM version pin",
                     "GIT_COMMITTER_EMAIL": "arm-versions@localhost"})
    commit = _git(root, ["commit-tree", tree, "-m",
                         f"{version_id}: the accepted tree, pinned for retrieval"], env=identity)
    existing = _git(root, ["tag", "--list", tag])
    if existing:
        tagged = _git(root, ["rev-list", "-n", "1", tag])
        if tagged != commit:
            raise ValueError(f"tag {tag} already points at {tagged}, not at this archive")
    else:
        _git(root, ["tag", tag, commit])
    entry["pinned"] = {"commit": commit, "tag": tag, "tree": tree}
    save(root, log)
    return {"id": version_id, "already_pinned": False, **entry["pinned"]}


def materialise(root, version_id: str, destination) -> dict:
    """Write a pinned version out of Git, without the local archive."""
    root = Path(root).resolve()
    log = load(root)
    entry = next((item for item in log["versions"] if item.get("id") == version_id), None)
    if entry is None or not entry.get("pinned"):
        raise KeyError(f"{version_id} is not pinned")
    target = Path(destination).resolve()
    if target.exists():
        raise FileExistsError(target)
    target.mkdir(parents=True)
    subprocess.run(f"git archive {entry['pinned']['tag']} | tar -x -C {target}",
                   shell=True, cwd=str(root), check=True)
    from arm.self_development import tree_fingerprint
    return {"id": version_id, "path": str(target), "fingerprint": tree_fingerprint(target)}
