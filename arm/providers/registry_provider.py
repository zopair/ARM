"""A provider that is a list: the registry, the rotation, and the switch log.

One task asks this provider for a tool; the provider asks the registry which
provider to use, calls it through its adapter, and moves on when one answers
"quota spent" or "key refused". Every choice and every switch is written down
with the provider, the ratio it was chosen on and the reason, and the counters
are persisted in the attempt log so the next task sees them.

A 429 is not a reason to leave: a short retry sets the provider aside for that
wait (capped) and the loop comes back to it in the same run. A real exhaustion
takes it out for the window. A provider whose endpoint is missing a value its
template needs is a typed configuration error, dropped like any other failure.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

from arm.providers import adapters, registry
from arm.providers.base import PLAN_STEPS, BuildResult, Provider, ProviderError
from arm.providers.contract import (DEFAULT_COOLDOWN_SECONDS, MAX_COOLDOWN_SECONDS, AuthFailed,
                                    Completion, ProviderError_, QuotaExhausted, RateLimited)
from arm.providers.gemini import build_different_prompt, build_prompt, build_reduced_prompt
from arm.providers.rotation import Ledger, budget_id, choose, window_key
from arm.providers.toolcode import parse_answer

DEFAULT_MAX_CALLS = 6
DEFAULT_TIMEOUT = 90


class RegistryProvider(Provider):
    name = "registry"
    makes_network_calls = True
    supports_repair = True
    supports_escalation = True

    def __init__(self, entries=None, keys=None, transport=None, timeout=DEFAULT_TIMEOUT,
                 max_calls=DEFAULT_MAX_CALLS, now=None, ledger=None, config=None,
                 environ=None, sleep=None):
        self.entries = list(entries if entries is not None else registry.entries())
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

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<RegistryProvider providers={len(self.entries)} calls={self.calls}/{self.max_calls}>"

    # -- the interface ---------------------------------------------------
    def plan(self, task) -> dict:
        return {"provider": self.name, "model": "rotation", "call_cap": self.max_calls,
                "command": task.command, "acceptance": task.acceptance_summary(),
                "steps": list(PLAN_STEPS)}

    def build(self, need: dict, acceptance: dict | None = None) -> BuildResult:
        return self._build_result(need, parse_answer(self._ask(build_prompt(need, acceptance))))

    def repair(self, need: dict, acceptance: dict | None = None, code: str = "",
               failure: str = "") -> BuildResult:
        if not (failure or "").strip():
            raise ProviderError("refusing to ask for a repair without the gate output")
        prompt = build_repair_prompt_for(need, acceptance, code, failure)
        return self._build_result(need, parse_answer(self._ask(prompt)))

    def escalate(self, need: dict, acceptance: dict | None = None, code: str = "",
                 failure: str = "") -> BuildResult:
        if not (failure or "").strip():
            raise ProviderError("refusing to escalate without the gate output")
        prompt = build_repair_prompt_for(need, acceptance, code, failure)
        return self._build_result(need, parse_answer(self._ask(prompt, strong=True)))

    def rebuild(self, need: dict, acceptance: dict | None = None, previous: str = "") -> BuildResult:
        prompt = build_different_prompt(need, acceptance, previous)
        return self._build_result(need, parse_answer(self._ask(prompt)))

    def reduce(self, need: dict, acceptance: dict | None = None, failure: str = "") -> BuildResult:
        prompt = build_reduced_prompt(need, acceptance, failure)
        return self._build_result(need, parse_answer(self._ask(prompt)))

    def _build_result(self, need: dict, tool: dict) -> BuildResult:
        capability = need.get("capability") or "unnamed gap"
        return BuildResult(
            name=tool["name"], code=tool["contents"], entry="run",
            purpose=f"Built by the model for the gap: {capability}.",
            inputs=["text: str", "params: dict"], outputs=["dict with output: str"],
            keywords=list(need.get("keywords") or []), params=dict(need.get("params") or {}),
            licence="in-repo (no separate licence)",
            source=f"built by ARM via the {self.name} provider (gap: {capability})",
        )

    # -- one call, through the rotation ----------------------------------
    def _ask(self, prompt: str, strong: bool = False) -> str:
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


def build_repair_prompt_for(need, acceptance, code, failure):
    from arm.providers.gemini import build_repair_prompt
    return build_repair_prompt(need, acceptance, code, failure)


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
