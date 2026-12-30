"""Attempt log: one JSON object per line, append only."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


class AttemptLog:
    def __init__(self, root):
        self.path = Path(root) / "logs" / "attempts.jsonl"

    def append(self, task_id: str, step: str, **fields) -> dict:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "task": task_id,
            "step": step,
        }
        record.update(fields)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return record

    def read(self) -> list:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
