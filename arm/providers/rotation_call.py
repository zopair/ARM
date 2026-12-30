"""One model call through the provider rotation.

This module owns the runtime half of the registry provider: choosing a provider,
calling its adapter, recording counters and cooldowns, and turning typed adapter
failures into the next rotation attempt. Keeping it separate leaves the provider
class as a thin contract and prompt facade instead of importing every
collaborator directly.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

from arm.providers import ProviderError, adapters
from arm.providers.contract import (DEFAULT_COOLDOWN_SECONDS, MAX_COOLDOWN_SECONDS,
                                    AuthFailed, Completion, ProviderError_,
                                    QuotaExhausted, RateLimited)
from arm.providers.rotation import Ledger, budget_id, choose, window_key

DEFAULT_MAX_CALLS = 6
DEFAULT_TIMEOUT = 90


class RotationCaller:
    """Stateful executor for one provider rotation."""

    def __init__(self, entries, keys=None, transport=None, timeout=DEFAULT_TIMEOUT,
                 max_calls=DEFAULT_MAX_CALLS, now=None, ledger=None, config=None,
                 environ=None, sleep=None):
        self.entries = list(entries)
        self._keys = dict(keys or {})
        self.transport = transport
        self.timeout = int(timeout)
        self.max_calls = int(max_calls)
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.ledger = ledger or Ledger()
        #: values an endpoint template needs, per provider id or by placeholder name
        self.config = dict(config or {})
        #: where an endpoint's other placeholders are read from; None means os.environ
        self.environ = environ
        #: how a cooldown is waited out; the tests pass a clock instead of a sleep
        self._sleep = sleep or time.sleep
        self.calls = 0
        self.reserved = 0
        self.call_log = []
        self.task_id = None
        self.last_model = None
        self.excluded = set()
        self.no_key_logged = set()

    # -- bookkeeping -----------------------------------------------------
    def attach(self, task_id, log) -> None:
        """Read the counters the log already holds, and keep writing to it."""
        self.task_id = task_id
        self.ledger = Ledger(records=log.read(), log=log)

    def start_task(self, task_id=None) -> None:
        self.calls = 0
        self.reserved = 0
        self.call_log = []
        self.excluded = set()
        self.no_key_logged = set()
        self.task_id = task_id
        self.last_model = None

    def reserve_calls(self, count: int = 1) -> None:
        self.reserved = max(0, int(count))

    def release_reservation(self) -> None:
        self.reserved = 0

    def _allowed_calls(self) -> int:
        return max(0, self.max_calls - self.reserved)

    def key_for(self, spec: dict) -> str:
        return (self._keys.get(spec["id"]) or os.environ.get(spec.get("key_env", ""), "")).strip()

    # -- one call, through the rotation ----------------------------------
    def ask(self, prompt: str, strong: bool = False) -> str:
        if self.calls >= self._allowed_calls():
            raise ProviderError(
                f"model call cap reached: {self.calls} of {self.max_calls} calls used for this task"
                + (f" ({self.reserved} held for the reduced route)" if self.reserved else "")
                + "; refusing to send another request")
        switches = []
        available = []
        for spec in self.entries:
            if self.key_for(spec):
                available.append(spec)
            elif spec["id"] not in self.no_key_logged:
                self.no_key_logged.add(spec["id"])
                self.call_log.append({"provider": spec["id"], "outcome": "no_key",
                                      "reason": f"no key for {spec['id']} in this environment"})
        waited = set()
        while True:
            now = self._now()
            choice = choose(available, self.ledger, now, exclude=self.excluded)
            if choice.provider is None:
                if choice.retry_at is not None and choice.retry_budget not in waited:
                    waited.add(choice.retry_budget)
                    seconds = min(max((choice.retry_at - now).total_seconds(), 0.0),
                                  MAX_COOLDOWN_SECONDS)
                    self.call_log.append({"provider": choice.retry_budget, "outcome": "wait",
                                          "seconds": round(seconds, 1),
                                          "reason": choice.reason})
                    self._sleep(seconds)
                    continue
                raise ProviderError(choice.reason)
            spec = choice.provider
            model = spec["models"]["strong" if strong else "build"]
            self.last_model = model
            entry = {"provider": spec["id"], "model": model,
                     "ratio": None if choice.ratio is None else round(choice.ratio, 4),
                     "reason": choice.reason, "route": spec["route"]}
            if switches:
                entry["switches"] = list(switches)
            try:
                completion: Completion = adapters.call(
                    spec, prompt=prompt, model=model, key=self.key_for(spec),
                    timeout=self.timeout, transport=self.transport,
                    config=self.config, environ=self.environ)
            except RateLimited as exc:
                seconds = exc.retry_after
                if seconds is None:
                    seconds = DEFAULT_COOLDOWN_SECONDS
                seconds = min(max(float(seconds), 1.0), MAX_COOLDOWN_SECONDS)
                self.ledger.record_cooldown(spec["id"], now, seconds, str(exc),
                                            budget=budget_id(spec))
                switches.append(f"{spec['id']} cooling down for {seconds:g}s ({exc})")
                self.call_log.append({**entry, "outcome": "cooling", "detail": str(exc),
                                      "cooldown": seconds})
                continue
            except QuotaExhausted as exc:
                self.excluded.add(spec["id"])
                switches.append(f"{spec['id']} dropped: quota ({exc})")
                if spec.get("capacity"):
                    self.ledger.record_exhausted(spec["id"], spec["capacity"]["window"], now,
                                                 str(exc), budget=budget_id(spec),
                                                 reset_at=exc.reset_at)
                self.call_log.append({**entry, "outcome": "quota", "detail": str(exc)})
                continue
            except AuthFailed as exc:
                self.excluded.add(spec["id"])
                switches.append(f"{spec['id']} dropped: auth ({exc})")
                self.call_log.append({**entry, "outcome": "auth", "detail": str(exc)})
                continue
            except ProviderError_ as exc:
                self.excluded.add(spec["id"])
                switches.append(f"{spec['id']} dropped: {exc}")
                self.call_log.append({**entry, "outcome": "error", "detail": str(exc)})
                continue
            self.calls += 1
            if spec.get("capacity"):
                self.ledger.record_use(spec["id"], spec["capacity"]["window"], now,
                                       budget=budget_id(spec), model=model, task=self.task_id)
            self.call_log.append({**entry, "outcome": "ok",
                                  "tokens_in": completion.tokens_in,
                                  "tokens_out": completion.tokens_out})
            return completion.text


def ledger_snapshot(entries, records, now=None) -> list:
    """What the rotation sees right now: used, capacity and reset per provider."""
    now = now or datetime.now(timezone.utc)
    ledger = Ledger(records=records)
    out = []
    for entry in entries:
        capacity = entry.get("capacity")
        budget = budget_id(entry)
        row = {"provider": entry["id"], "budget": budget, "route": entry["route"],
               "vendor": entry["vendor"], "capacity": capacity,
               "capacity_text": entry.get("capacity_text")}
        if capacity:
            row["used"] = ledger.used(budget, capacity["window"], now)
            row["window"] = window_key(capacity["window"], now)
            row["ratio"] = round(row["used"] / capacity["limit"], 4)
        until = ledger.exhausted_until(budget)
        row["exhausted_until"] = until.isoformat(timespec="seconds") if until else None
        cooling = ledger.cooling_until(budget)
        row["cooling_until"] = cooling.isoformat(timespec="seconds") if cooling else None
        out.append(row)
    return out
