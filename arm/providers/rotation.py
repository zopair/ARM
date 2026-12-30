"""The rotation: pick the provider with the most room left, and say why.

The counter lives in the attempt log, one ``provider_use`` record per call, so
the numbers in a report can be reproduced from the log alone.

Counting is by *budget*, not by entry. Two entries can be one allowance: groq
and groq-qwen are two models behind one Groq key and one 100-requests-a-day
counter, so they carry the same ``budget`` id and together spend 100, not 100
each.

A 429 is not one thing. A burst that clears in seconds puts the provider aside
for that wait (``provider_cooldown``, capped) and it comes back in the same run;
only a real exhaustion — an explicit limit message, or a reset time with no
short retry — takes it out for the window (``provider_exhausted``).

Selection is deterministic:

1. a provider whose window reset time has passed comes back;
2. a provider that reached its limit in this window stays out;
3. a provider inside a cooldown is skipped until the cooldown ends;
4. among the rest, the lowest used / capacity ratio wins;
5. equal ratios go to the stronger model (a lower ``quality`` number);
6. a provider with no counted capacity is a last resort, chosen only when no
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


def budget_id(entry: dict) -> str:
    """The counter this entry draws on. Entries that share a key share a budget."""
    return entry.get("budget") or entry["id"]


def _budget_of(record: dict) -> str | None:
    return record.get("budget") or record.get("provider")


def _moment(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


@dataclass
class Choice:
    provider: dict | None
    ratio: float | None
    reason: str
    #: the earliest cooldown end among the providers that were skipped for one
    retry_at: datetime | None = None
    #: the budget whose cooldown that is
    retry_budget: str | None = None

    def to_dict(self) -> dict:
        return {"provider": self.provider["id"] if self.provider else None,
                "ratio": None if self.ratio is None else round(self.ratio, 4),
                "reason": self.reason,
                "retry_at": self.retry_at.isoformat(timespec="seconds") if self.retry_at else None}


class Ledger:
    """The counters, read from the log and written back to it."""

    def __init__(self, records=None, log=None):
        self.records = list(records or [])
        self.log = log

    def _latest(self, step: str, budget: str, field: str):
        latest = None
        for record in self.records:
            if record.get("step") != step or _budget_of(record) != budget:
                continue
            moment = _moment(record.get(field))
            if moment is None:
                continue
            if latest is None or moment > latest:
                latest = moment
        return latest

    def used(self, budget: str, window: str, now: datetime) -> int:
        key = window_key(window, now)
        return sum(1 for record in self.records
                   if record.get("step") == "provider_use"
                   and _budget_of(record) == budget
                   and record.get("window") == key)

    def exhausted_until(self, budget: str):
        return self._latest("provider_exhausted", budget, "reset_at")

    def cooling_until(self, budget: str):
        return self._latest("provider_cooldown", budget, "until")

    def _write(self, record: dict) -> dict:
        self.records.append(record)
        if self.log:
            self.log.append("-", record["step"],
                            **{key: value for key, value in record.items() if key != "step"})
        return record

    def record_use(self, provider_id: str, window: str, now: datetime, budget: str | None = None,
                   **extra) -> dict:
        return self._write({"step": "provider_use", "provider": provider_id,
                            "budget": budget or provider_id,
                            "window": window_key(window, now), **extra})

    def record_exhausted(self, provider_id: str, window: str, now: datetime, reason: str,
                         budget: str | None = None, reset_at=None) -> dict:
        return self._write({"step": "provider_exhausted", "provider": provider_id,
                            "budget": budget or provider_id,
                            "window": window_key(window, now),
                            "reset_at": (reset_at or next_reset(window, now)).isoformat(
                                timespec="seconds"),
                            "reason": reason})

    def record_cooldown(self, provider_id: str, now: datetime, seconds: float, reason: str,
                        budget: str | None = None) -> dict:
        return self._write({"step": "provider_cooldown", "provider": provider_id,
                            "budget": budget or provider_id,
                            "seconds": round(float(seconds), 1),
                            "until": (now + timedelta(seconds=seconds)).isoformat(
                                timespec="seconds"),
                            "reason": reason})


def choose(entries, ledger: Ledger, now: datetime, exclude=()) -> Choice:
    now = now.astimezone(timezone.utc)
    available, switches = [], []
    retry_at, retry_budget = None, None
    for entry in entries:
        if entry["id"] in exclude:
            switches.append(f"{entry['id']} excluded: it already failed in this run")
            continue
        budget = budget_id(entry)
        cooling = ledger.cooling_until(budget)
        if cooling is not None and cooling > now:
            switches.append(f"{entry['id']} cooling down until "
                            f"{cooling.isoformat(timespec='seconds')} (429 with a short retry)")
            if retry_at is None or cooling < retry_at:
                retry_at, retry_budget = cooling, budget
            continue
        capacity = entry.get("capacity")
        if capacity:
            window = capacity["window"]
            until = ledger.exhausted_until(budget)
            if until is not None and until > now:
                switches.append(f"{entry['id']} out until {until.isoformat(timespec='minutes')} "
                                f"(quota reached)")
                continue
            used = ledger.used(budget, window, now)
            if used >= capacity["limit"]:
                switches.append(f"{entry['id']} out for this {window}: {used}/{capacity['limit']} used")
                continue
            available.append((used / capacity["limit"], entry, used, capacity))
        else:
            available.append((None, entry, None, None))

    if not available:
        return Choice(None, None,
                      "no provider is available: " + "; ".join(switches or ["none configured"]),
                      retry_at, retry_budget)

    counted = [item for item in available if item[0] is not None]
    if counted:
        counted.sort(key=lambda item: (item[0], item[1].get("quality", 99), item[1]["id"]))
        ratio, entry, used, capacity = counted[0]
        reason = (f"lowest used/capacity: {used}/{capacity['limit']} "
                  f"= {ratio:.4f} for this {capacity['window']}")
        if switches:
            reason += "; " + "; ".join(switches)
        return Choice(entry, ratio, reason, retry_at, retry_budget)

    # nothing with a counted capacity: fall back to the strongest unknown one
    available.sort(key=lambda item: (item[1].get("quality", 99), item[1]["id"]))
    entry = available[0][1]
    reason = ("no provider with a counted capacity is available, so the strongest uncounted one "
              f"is used: {entry['id']} ({entry.get('capacity_text') or 'capacity not published'})")
    if switches:
        reason += "; " + "; ".join(switches)
    return Choice(entry, None, reason, retry_at, retry_budget)
