"""The rotation: pick the provider with the most room left, and say why.

The counter lives in the attempt log, one ``provider_use`` record per call, so
the numbers in a report can be reproduced from the log alone. A provider that
answers 429 leaves the rotation until its window resets, and that is recorded
too, with the time it comes back.

Selection is deterministic:

1. a provider whose window reset time has passed comes back;
2. a provider that reached its limit in this window stays out;
3. among the rest, the lowest used / capacity ratio wins;
4. equal ratios go to the stronger model (a lower ``quality`` number);
5. a provider with no counted capacity is a last resort, chosen only when no
   provider with a capacity is available, and the reason says so.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


def window_key(window: str, now: datetime) -> str:
    now = now.astimezone(timezone.utc)
    if window == "month":
        return now.strftime("%Y-%m")
    return now.strftime("%Y-%m-%d")


def next_reset(window: str, now: datetime) -> datetime:
    now = now.astimezone(timezone.utc)
    if window == "month":
        first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        year, month = (first.year + 1, 1) if first.month == 12 else (first.year, first.month + 1)
        return first.replace(year=year, month=month)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight + timedelta(days=1)


@dataclass
class Choice:
    provider: dict | None
    ratio: float | None
    reason: str

    def to_dict(self) -> dict:
        return {"provider": self.provider["id"] if self.provider else None,
                "ratio": None if self.ratio is None else round(self.ratio, 4),
                "reason": self.reason}


class Ledger:
    """The counters, read from the log and written back to it."""

    def __init__(self, records=None, log=None):
        self.records = list(records or [])
        self.log = log

    def used(self, provider_id: str, window: str, now: datetime) -> int:
        key = window_key(window, now)
        return sum(1 for record in self.records
                   if record.get("step") == "provider_use"
                   and record.get("provider") == provider_id
                   and record.get("window") == key)

    def exhausted_until(self, provider_id: str):
        latest = None
        for record in self.records:
            if record.get("step") != "provider_exhausted" or record.get("provider") != provider_id:
                continue
            try:
                until = datetime.fromisoformat(str(record.get("reset_at")))
            except (TypeError, ValueError):
                continue
            if latest is None or until > latest:
                latest = until
        return latest

    def record_use(self, provider_id: str, window: str, now: datetime, **extra) -> dict:
        record = {"step": "provider_use", "provider": provider_id,
                  "window": window_key(window, now), **extra}
        self.records.append(record)
        if self.log:
            self.log.append("-", "provider_use", **{key: value for key, value in record.items()
                                                    if key != "step"})
        return record

    def record_exhausted(self, provider_id: str, window: str, now: datetime, reason: str) -> dict:
        record = {"step": "provider_exhausted", "provider": provider_id,
                  "window": window_key(window, now),
                  "reset_at": next_reset(window, now).isoformat(timespec="seconds"),
                  "reason": reason}
        self.records.append(record)
        if self.log:
            self.log.append("-", "provider_exhausted",
                            **{key: value for key, value in record.items() if key != "step"})
        return record


def choose(entries, ledger: Ledger, now: datetime, exclude=()) -> Choice:
    now = now.astimezone(timezone.utc)
    available, switches = [], []
    for entry in entries:
        if entry["id"] in exclude:
            switches.append(f"{entry['id']} excluded: it already failed in this run")
            continue
        capacity = entry.get("capacity")
        if capacity:
            window = capacity["window"]
            until = ledger.exhausted_until(entry["id"])
            if until is not None and until > now:
                switches.append(f"{entry['id']} out until {until.isoformat(timespec='minutes')} "
                                f"(quota reached)")
                continue
            used = ledger.used(entry["id"], window, now)
            if used >= capacity["limit"]:
                switches.append(f"{entry['id']} out for this {window}: {used}/{capacity['limit']} used")
                continue
            available.append((used / capacity["limit"], entry, used, capacity))
        else:
            available.append((None, entry, None, None))

    if not available:
        return Choice(None, None, "no provider is available: " + "; ".join(switches or ["none configured"]))

    counted = [item for item in available if item[0] is not None]
    if counted:
        counted.sort(key=lambda item: (item[0], item[1].get("quality", 99), item[1]["id"]))
        ratio, entry, used, capacity = counted[0]
        reason = (f"lowest used/capacity: {used}/{capacity['limit']} "
                  f"= {ratio:.4f} for this {capacity['window']}")
        if switches:
            reason += "; " + "; ".join(switches)
        return Choice(entry, ratio, reason)

    # nothing with a counted capacity: fall back to the strongest unknown one
    available.sort(key=lambda item: (item[1].get("quality", 99), item[1]["id"]))
    entry = available[0][1]
    reason = ("no provider with a counted capacity is available, so the strongest uncounted one "
              f"is used: {entry['id']} ({entry.get('capacity_text') or 'capacity not published'})")
    if switches:
        reason += "; " + "; ".join(switches)
    return Choice(entry, None, reason)
