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

The runtime rotation lives in :mod:`arm.providers.rotation_call` and the prompt
and answer contract in :mod:`arm.providers.tool_requests`; this module keeps the
provider-facing facade and its bookkeeping properties.
"""

from __future__ import annotations

from arm.providers import PLAN_STEPS, BuildResult, Provider, ProviderError, registry
from arm.providers.rotation_call import RotationCaller
from arm.providers.rotation_call import ledger_snapshot as _ledger_snapshot
from arm.providers.tool_requests import (build_request, build_result,
                                         different_request, parse_tool,
                                         reduced_request, repair_request)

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
        resolved = list(entries if entries is not None else registry.entries())
        self._caller = RotationCaller(
            resolved, keys=keys, transport=transport, timeout=timeout,
            max_calls=max_calls, now=now, ledger=ledger, config=config,
            environ=environ, sleep=sleep)

    # -- bookkeeping -----------------------------------------------------
    @property
    def entries(self) -> list:
        return self._caller.entries

    @property
    def calls(self) -> int:
        return self._caller.calls

    @property
    def reserved(self) -> int:
        return self._caller.reserved

    @property
    def call_log(self) -> list:
        return self._caller.call_log

    @property
    def ledger(self):
        return self._caller.ledger

    @ledger.setter
    def ledger(self, value) -> None:
        self._caller.ledger = value

    @property
    def task_id(self):
        return self._caller.task_id

    @property
    def last_model(self):
        return self._caller.last_model

    @property
    def max_calls(self) -> int:
        return self._caller.max_calls

    @property
    def timeout(self) -> int:
        return self._caller.timeout

    @property
    def transport(self):
        return self._caller.transport

    @property
    def config(self) -> dict:
        return self._caller.config

    @property
    def environ(self):
        return self._caller.environ

    @property
    def excluded(self) -> set:
        return self._caller.excluded

    @property
    def no_key_logged(self) -> set:
        return self._caller.no_key_logged

    def _allowed_calls(self) -> int:
        return self._caller._allowed_calls()

    def _ask(self, prompt: str, strong: bool = False) -> str:
        return self._caller.ask(prompt, strong)

    def attach(self, task_id, log) -> None:
        """Read the counters the log already holds, and keep writing to it."""
        self._caller.attach(task_id, log)

    def start_task(self, task_id=None) -> None:
        self._caller.start_task(task_id)

    def reserve_calls(self, count: int = 1) -> None:
        self._caller.reserve_calls(count)

    def release_reservation(self) -> None:
        self._caller.release_reservation()

    def key_for(self, spec: dict) -> str:
        return self._caller.key_for(spec)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<RegistryProvider providers={len(self.entries)} calls={self.calls}/{self.max_calls}>"

    # -- the interface ---------------------------------------------------
    def plan(self, task) -> dict:
        return {"provider": self.name, "model": "rotation", "call_cap": self.max_calls,
                "command": task.command, "acceptance": task.acceptance_summary(),
                "steps": list(PLAN_STEPS)}

    def build(self, need: dict, acceptance: dict | None = None) -> BuildResult:
        prompt = build_request(need, acceptance)
        return build_result(need, parse_tool(self._caller.ask(prompt)), self.name)

    def repair(self, need: dict, acceptance: dict | None = None, code: str = "",
               failure: str = "") -> BuildResult:
        if not (failure or "").strip():
            raise ProviderError("refusing to ask for a repair without the gate output")
        prompt = build_repair_prompt_for(need, acceptance, code, failure)
        return build_result(need, parse_tool(self._caller.ask(prompt)), self.name)

    def escalate(self, need: dict, acceptance: dict | None = None, code: str = "",
                 failure: str = "") -> BuildResult:
        if not (failure or "").strip():
            raise ProviderError("refusing to escalate without the gate output")
        prompt = build_repair_prompt_for(need, acceptance, code, failure)
        return build_result(need, parse_tool(self._caller.ask(prompt, strong=True)), self.name)

    def rebuild(self, need: dict, acceptance: dict | None = None, previous: str = "") -> BuildResult:
        prompt = different_request(need, acceptance, previous)
        return build_result(need, parse_tool(self._caller.ask(prompt)), self.name)

    def reduce(self, need: dict, acceptance: dict | None = None, failure: str = "") -> BuildResult:
        prompt = reduced_request(need, acceptance, failure)
        return build_result(need, parse_tool(self._caller.ask(prompt)), self.name)


def build_repair_prompt_for(need, acceptance, code, failure):
    return repair_request(need, acceptance, code, failure)


def ledger_snapshot(entries, records, now=None) -> list:
    """What the rotation sees right now: used, capacity and reset per provider."""
    return _ledger_snapshot(entries, records, now)
