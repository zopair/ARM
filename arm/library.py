"""The tool library and its index.

library/manifest.json is the index ARM searches before it searches anywhere
else. Every tool gets one entry: name, one-line purpose, inputs, outputs,
keywords, test status, source and licence.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

REQUIRED_FIELDS = ("name", "purpose", "inputs", "outputs", "keywords", "test_status", "source", "licence")


class LibraryError(RuntimeError):
    pass


def _tokens(text: str) -> set:
    return {word for word in re.split(r"[^a-z0-9]+", text.lower()) if word}


def code_fingerprint(code: str) -> str:
    """Stable digest of one tool source, so cached gate evidence can be trusted.

    Gate statuses are recorded at promotion time. A library reuse may skip the
    expensive lint and security subprocesses only while the tool file still
    matches the exact source those gates judged.
    """
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


class Hit:
    def __init__(self, entry: dict, score: int, path: Path):
        self.entry = entry
        self.score = score
        self.path = path

    @property
    def name(self) -> str:
        return self.entry["name"]

    @property
    def entry_point(self) -> str:
        return self.entry.get("entry", "run")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Hit {self.name} score={self.score}>"


class Library:
    def __init__(self, root):
        self.root = Path(root)
        self.manifest_path = self.root / "library" / "manifest.json"
        self.tools_dir = self.root / "library" / "tools"

    # -- reading ---------------------------------------------------------
    def load(self) -> dict:
        if not self.manifest_path.exists():
            return {"version": 1, "tools": []}
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        data.setdefault("tools", [])
        return data

    def save(self, data: dict) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def entries(self) -> list:
        return self.load()["tools"]

    def find(self, name: str):
        for entry in self.entries():
            if entry["name"] == name:
                return entry
        return None

    def tool_path(self, name: str) -> Path:
        return self.tools_dir / f"{name}.py"

    # -- searching -------------------------------------------------------
    def search(self, need: dict, min_score: int = 2) -> list:
        """Rank library tools against the need. Keywords weigh more than prose."""
        wanted = [word.lower() for word in need.get("keywords", [])]
        capability_tokens = _tokens(need.get("capability", ""))
        hits = []
        for entry in self.entries():
            keywords = {word.lower() for word in entry.get("keywords", [])}
            prose = _tokens(entry.get("purpose", "") + " " + entry.get("name", ""))
            score = 0
            for word in wanted:
                if word in keywords:
                    score += 3
                elif word in prose:
                    score += 1
            score += len(capability_tokens & (keywords | prose))
            if score >= min_score:
                hits.append(Hit(entry, score, self.tool_path(entry["name"])))
        hits.sort(key=lambda hit: (-hit.score, hit.name))
        return hits

    # -- writing ---------------------------------------------------------
    def promote(self, *, name, code, entry_point, purpose, inputs, outputs, keywords,
                source, licence, params=None, test_status="passed",
                gate_status=None) -> dict:
        if not code.strip():
            raise LibraryError("refusing to promote an empty tool")
        self.tools_dir.mkdir(parents=True, exist_ok=True)
        self.tool_path(name).write_text(code, encoding="utf-8")
        entry = {
            "name": name,
            "purpose": purpose,
            "entry": entry_point,
            "inputs": inputs,
            "outputs": outputs,
            "keywords": list(keywords),
            "params": params or {},
            "test_status": test_status,
            "source": source,
            "licence": licence,
            "added_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "reuse_count": 0,
            "code_sha256": code_fingerprint(code),
        }
        if isinstance(gate_status, dict):
            entry["gate_status"] = {
                key: gate_status[key]
                for key in ("ruff", "bandit", "isolation")
                if key in gate_status
            }
        missing = [field for field in REQUIRED_FIELDS if not entry.get(field)]
        if missing:
            raise LibraryError("manifest entry is missing " + ", ".join(missing))
        data = self.load()
        data["tools"] = [item for item in data["tools"] if item["name"] != name] + [entry]
        self.save(data)
        return entry

    def gate_evidence(self, name: str):
        """Stored gate statuses for a tool whose file is unchanged, else None.

        Missing entries, malformed evidence and edited tool files all return
        None so the caller can fall back to running the live code gates.
        """
        entry = self.find(name)
        if not entry:
            return None
        status = entry.get("gate_status")
        digest = entry.get("code_sha256")
        if not isinstance(status, dict) or not isinstance(digest, str) or not digest:
            return None
        path = self.tool_path(name)
        if not path.is_file():
            return None
        try:
            code = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        if code_fingerprint(code) != digest:
            return None
        return dict(status)

    def record_reuse(self, name: str) -> dict:
        data = self.load()
        for entry in data["tools"]:
            if entry["name"] == name:
                entry["reuse_count"] = int(entry.get("reuse_count", 0)) + 1
                entry["last_used_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                self.save(data)
                return entry
        raise LibraryError(f"no library entry named {name}")
