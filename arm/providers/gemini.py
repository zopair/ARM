"""Gemini provider: asks a Google model for the code of one small tool.

The provider asks for one thing only: the source of a single small tool that
fills the gap. Everything else in the harness stays deterministic. The key is
read from ``GEMINI_API_KEY``, sent in a request header, and never written to the
repository, a log line, an error message or a report.

Guard rails:

* a hard call cap per task counts every HTTP attempt, retries included, so a
  single task cannot burn the free quota
* a request timeout on every call
* retry with exponential backoff on 429 and 5xx only; any other refusal fails
  at once with the API's own reason
* the answer must be JSON holding a file name and its contents, and the
  contents must parse with ``ast`` and define ``run(text, params)``. A
  non-parsing answer is a failed build: it is never written as a candidate and
  never promoted.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request

from arm.providers.base import PLAN_STEPS, BuildResult, Provider, ProviderError
from arm.providers.toolcode import task_brief, validate_tool  # noqa: F401  (re-exported)

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_STRONG_MODEL = "gemini-3.5-flash"
#: one task may use this many model calls: build, repair, stronger model, then the
#: different-method, split and reduced routes
DEFAULT_MAX_CALLS = 6
DEFAULT_TIMEOUT = 90
DEFAULT_MAX_RETRIES = 2
DEFAULT_BACKOFF_SECONDS = 1.0
RETRY_STATUSES = (429, 500, 502, 503, 504)
MAX_TOKENS = 4096


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _urllib_transport(url, headers, payload, timeout):
    """POST the payload. Returns (status, body). Never puts the key in the URL."""
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        raise ProviderError(f"could not reach the Gemini API: {exc}") from exc


def _truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + "\n... (truncated)"


def build_prompt(need: dict, acceptance: dict | None = None) -> str:
    """The one request: the gap, the acceptance criteria, and the shape to answer in."""
    header = "\n".join([
        "You write one small Python tool for ARM, a harness that fills a gap in its own tool library.",
        "",
        "Answer with JSON only, in exactly this shape:",
        '{"path": "tool_name.py", "contents": "<the complete Python source of the tool>"}',
        "No prose, no markdown fences, no explanation.",
        "",
    ])
    footer = "\n".join([
        "",
        "Use a file name of lowercase letters, digits and underscores ending in .py, for example",
        "dedupe_lines.py.",
    ])
    return header + task_brief(need, acceptance) + footer


def build_repair_prompt(need: dict, acceptance: dict | None, code: str, failure: str,
                        file_name: str = "tool.py") -> str:
    """The one repair request: the exact gate output and the code that failed it."""
    return (
        "You wrote one small Python tool for ARM and it failed the promotion gates. "
        "Fix it and answer with the corrected file.\n\n"
        "The exact output of the gates that failed:\n"
        f"{_truncate(failure, 2500)}\n\n"
        f"The tool you wrote, saved as {file_name}:\n```python\n{_truncate(code, 4000)}\n```\n\n"
        "Rewrite it so every gate passes. The rules below are unchanged.\n\n"
        + build_prompt(need, acceptance)
    )


def build_different_prompt(need: dict, acceptance: dict | None, previous: str) -> str:
    """A fresh build that must not repeat the approach that already failed."""
    return (
        "An earlier route at this gap failed. Build the tool a different way.\n\n"
        f"What failed: {_truncate(previous, 1500)}\n\n"
        "Do not reuse that approach, that structure or that code. Pick a materially different\n"
        "method for the same goal.\n\n"
        + build_prompt(need, acceptance)
    )


def build_reduced_prompt(need: dict, acceptance: dict | None, failure: str) -> str:
    """The last rung: build the smallest useful piece instead of the whole tool."""
    capability = need.get("capability") or "an unnamed gap"
    params = json.dumps(need.get("params") or {}, ensure_ascii=False)
    return "\n".join([
        "The full tool for this gap could not be built and gated. Build the smallest useful",
        "piece of it instead, so the task can still produce something.",
        "",
        "Answer with JSON only, in exactly this shape:",
        '{"path": "tool_name.py", "contents": "<the complete Python source of the tool>"}',
        "No prose, no markdown fences.",
        "",
        "Keep the core of the job and drop the edge cases, the options and the extras. Do less",
        "rather than fail: it must run on the real input without raising. In the module docstring,",
        "state in one line what it does and what it does not cover.",
        "",
        f"Gap: {capability}",
        f"params that will be passed to run: {params}",
        "",
        "Why the full attempts failed:",
        _truncate(failure, 2000),
        "",
        "The rules are unchanged:",
        "- one Python 3.10 file, standard library only",
        "- no network call, no file write, no subprocess, no exec, no environment variable",
        '- define def run(text, params) and return a dict with a string key "output"',
        "- formatted the way `ruff format` writes it, with no lint errors and nothing bandit reports",
    ])


def _strip_fence(text: str) -> str:
    if not text.startswith("```"):
        return text
    text = re.sub(r"^```[A-Za-z0-9_-]*[ \t]*\r?\n?", "", text)
    text = re.sub(r"\r?\n?```[ \t]*$", "", text)
    return text.strip()


def parse_tool_answer(answer: str) -> dict:
    """Turn the model's text into {"path", "name", "contents"}; refuse anything else."""
    text = _strip_fence((answer or "").strip())
    if not text:
        raise ProviderError("the model returned an empty answer")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ProviderError(
                "the model's answer is not a JSON object with path and contents"
            ) from None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ProviderError(
                f"the model's answer is not valid JSON: {exc.msg} (line {exc.lineno})"
            ) from exc
    if not isinstance(data, dict):
        raise ProviderError("the model's answer is not a JSON object with path and contents")
    return validate_tool(data)


def _answer_text(body: str) -> str:
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"the Gemini API returned a body that is not JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ProviderError("the Gemini API returned a body that is not a JSON object")
    blocked = (data.get("promptFeedback") or {}).get("blockReason")
    if blocked:
        raise ProviderError(f"the model refused the prompt: {blocked}")
    candidates = data.get("candidates") or []
    if not candidates:
        raise ProviderError("the model returned no candidate answer")
    candidate = candidates[0] or {}
    parts = ((candidate.get("content") or {}).get("parts")) or []
    text = "".join(str(part.get("text") or "") for part in parts).strip()
    if not text:
        finish = candidate.get("finishReason") or "unknown"
        raise ProviderError(f"the model returned no text (finish reason: {finish})")
    return text


def _error_reason(status: int, body: str) -> str:
    message, status_text = "", ""
    try:
        error = (json.loads(body) or {}).get("error") or {}
        message = str(error.get("message") or "")
        status_text = str(error.get("status") or "")
    except (json.JSONDecodeError, AttributeError, TypeError):
        pass
    reason = f"HTTP {status}"
    if status_text:
        reason += f" {status_text}"
    if message:
        reason += f": {message[:300]}"
    if status == 429:
        reason += " (free-tier quota or rate limit)"
    return reason


class GeminiProvider(Provider):
    name = "gemini"
    makes_network_calls = True
    supports_repair = True
    supports_escalation = True

    def __init__(self, api_key=None, model=None, max_calls=None, timeout=None,
                 max_retries=DEFAULT_MAX_RETRIES, transport=None, sleep=time.sleep,
                 backoff_seconds=None):
        self._api_key = (os.environ.get("GEMINI_API_KEY", "") if api_key is None else api_key).strip()
        self.model = model or os.environ.get("ARM_GEMINI_MODEL", DEFAULT_MODEL)
        self.strong_model = os.environ.get("ARM_GEMINI_STRONG_MODEL", DEFAULT_STRONG_MODEL)
        self.max_calls = int(max_calls if max_calls is not None
                             else _env_int("ARM_GEMINI_MAX_CALLS", DEFAULT_MAX_CALLS))
        self.timeout = int(timeout if timeout is not None
                           else _env_int("ARM_GEMINI_TIMEOUT", DEFAULT_TIMEOUT))
        self.max_retries = int(max_retries)
        self._transport = transport or _urllib_transport
        self._sleep = sleep
        self.backoff_seconds = float(backoff_seconds if backoff_seconds is not None
                                     else _env_float("ARM_GEMINI_BACKOFF", DEFAULT_BACKOFF_SECONDS))
        self.calls = 0
        self.reserved = 0
        self.retries_used = 0
        self.call_log = []
        self.task_id = None
        self.last_model = None

    # -- bookkeeping -----------------------------------------------------
    @property
    def key_present(self) -> bool:
        return bool(self._api_key)

    def start_task(self, task_id=None) -> None:
        """Reset the per-task call counter so the cap holds for each task, not per run."""
        self.calls = 0
        self.retries_used = 0
        self.call_log = []
        self.task_id = task_id
        self.last_model = None

    def reserve_calls(self, count: int = 1) -> None:
        """Hold calls back so a retry cannot take the slot the reduced route needs."""
        self.reserved = max(0, int(count))

    def release_reservation(self) -> None:
        self.reserved = 0

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<GeminiProvider model={self.model} calls={self.calls}/{self.max_calls}>"

    # -- the interface ---------------------------------------------------
    def plan(self, task) -> dict:
        """No model call here: the provider is asked for tool code and nothing else."""
        return {
            "provider": self.name,
            "model": self.model,
            "call_cap": self.max_calls,
            "command": task.command,
            "acceptance": task.acceptance_summary(),
            "steps": list(PLAN_STEPS),
        }

    def build(self, need: dict, acceptance: dict | None = None) -> BuildResult:
        answer = self._generate(build_prompt(need, acceptance))
        return self._build_result(need, parse_tool_answer(answer))

    def repair(self, need: dict, acceptance: dict | None = None, code: str = "",
               failure: str = "") -> BuildResult:
        """One more attempt, with the exact gate output, counted against the same cap."""
        if not (failure or "").strip():
            raise ProviderError("refusing to ask for a repair without the gate output")
        answer = self._generate(build_repair_prompt(need, acceptance, code, failure))
        return self._build_result(need, parse_tool_answer(answer))

    def escalate(self, need: dict, acceptance: dict | None = None, code: str = "",
                 failure: str = "") -> BuildResult:
        """One attempt on the stronger model, counted against the same cap."""
        if not (failure or "").strip():
            raise ProviderError("refusing to escalate without the gate output")
        prompt = build_repair_prompt(need, acceptance, code, failure)
        answer = self._generate(prompt, model=self.strong_model)
        return self._build_result(need, parse_tool_answer(answer))

    def rebuild(self, need: dict, acceptance: dict | None = None, previous: str = "") -> BuildResult:
        """A fresh build on a different method, counted against the same cap."""
        prompt = build_different_prompt(need, acceptance, previous)
        answer = self._generate(prompt)
        return self._build_result(need, parse_tool_answer(answer))

    def reduce(self, need: dict, acceptance: dict | None = None, failure: str = "") -> BuildResult:
        """The smallest useful piece of the gap, counted against the same cap."""
        prompt = build_reduced_prompt(need, acceptance, failure)
        answer = self._generate(prompt)
        return self._build_result(need, parse_tool_answer(answer))

    def _build_result(self, need: dict, tool: dict) -> BuildResult:
        capability = need.get("capability") or "unnamed gap"
        return BuildResult(
            name=tool["name"],
            code=tool["contents"],
            entry="run",
            purpose=f"Built by the model for the gap: {capability}.",
            inputs=["text: str", "params: dict"],
            outputs=["dict with output: str"],
            keywords=list(need.get("keywords") or []),
            params=dict(need.get("params") or {}),
            licence="in-repo (no separate licence)",
            source=f"built by ARM via gemini provider (model {self.model}; gap: {capability})",
        )

    # -- one call, capped, timed out, retried only on 429 and 5xx --------
    def _generate(self, prompt: str, model: str | None = None) -> str:
        if not self._api_key:
            raise ProviderError(
                "GEMINI_API_KEY is not set, so the gemini provider cannot ask a model; "
                "set it in the environment or run with --provider dry-run"
            )
        model = model or self.model
        url = f"{API_ROOT}/models/{model}:generateContent"
        payload = json.dumps({
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": MAX_TOKENS,
                "responseMimeType": "application/json",
            },
        }).encode("utf-8")
        headers = {"Content-Type": "application/json", "x-goog-api-key": self._api_key}

        last_reason = ""
        while True:
            if self.calls >= self._allowed_calls():
                raise ProviderError(self._cap_message(last_reason))
            self.calls += 1
            self.last_model = model
            status, body = self._transport(url, headers, payload, self.timeout)
            self.call_log.append({"call": self.calls, "model": model, "status": status})
            if status == 200:
                return _answer_text(body)
            last_reason = _error_reason(status, body)
            if status not in RETRY_STATUSES:
                raise ProviderError(f"the Gemini API refused the request: {last_reason}")
            if self.calls >= self._allowed_calls():
                raise ProviderError(self._cap_message(last_reason))
            if self.retries_used >= self.max_retries:
                raise ProviderError(
                    f"the Gemini API kept failing after {self.calls} calls: {last_reason}"
                )
            self.retries_used += 1
            delay = self.backoff_seconds * (2 ** (self.retries_used - 1))
            self.call_log[-1]["backoff_seconds"] = delay
            self._sleep(delay)

    def _allowed_calls(self) -> int:
        """The cap minus what is held back for another route."""
        return max(0, self.max_calls - self.reserved)

    def _cap_message(self, last_reason: str) -> str:
        message = (
            f"model call cap reached: {self.calls} of {self.max_calls} calls used for this task"
        )
        if self.reserved:
            message += f" ({self.reserved} call(s) held for the reduced route)"
        if last_reason:
            message += f" (last response: {last_reason})"
        return message + "; refusing to send another request"
