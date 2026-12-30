"""The two request shapes every registry entry uses.

``openai_chat`` covers every provider that speaks the OpenAI chat-completions
API, which is all of them but Gemini: Groq, Cohere (its compatibility endpoint),
Cloudflare Workers AI (its OpenAI-compatible endpoint) and OpenRouter.
``gemini_generate`` covers Gemini's own REST shape.

An adapter does one thing: send a prompt, return a :class:`Completion`, and raise
a typed error when it cannot. It does not retry, switch provider, or judge the
answer; that belongs to the rotation and the harness.

An endpoint is a template. ``{model}`` comes from the call; every other
placeholder comes from the entry's own config or from an environment variable of
the same name (or of the name the entry names in ``config_env``). Cloudflare's
URL carries ``{CLOUDFLARE_ACCOUNT_ID}``. A placeholder with nothing to fill it
raises :class:`ProviderConfiguration`, a typed provider error, so the rotation
drops that one provider and moves on rather than the run dying on a KeyError.

A 429 is read before it is raised: a short ``Retry-After`` is a cooldown, an
explicit limit message or a reset header is the window's allowance spent.
"""

from __future__ import annotations

import json
import os
import re
import string
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from arm.providers.contract import (MAX_COOLDOWN_SECONDS, AuthFailed, BadResponse, Completion,
                                    ProviderConfiguration, ProviderError_, QuotaExhausted,
                                    RateLimited, RequestTimeout)

#: words a provider uses when the allowance itself is gone, not a burst
EXHAUSTION_WORDS = ("quota", "insufficient_quota", "credit", "billing", "allowance",
                    "per day", "per month", "daily", "monthly", "rpd", "tpd",
                    "requests per day", "requests per month")

#: headers that say when the window resets (not the retry hint)
RESET_HEADERS = ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens",
                 "x-ratelimit-reset", "ratelimit-reset")

_DURATION = re.compile(r"\s*(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?\s*")


def urllib_transport(url, headers, payload, timeout):
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return (response.status, response.read().decode("utf-8", "replace"),
                    dict(response.headers.items()))
    except urllib.error.HTTPError as exc:
        return (exc.code, exc.read().decode("utf-8", "replace"),
                dict(exc.headers.items()) if exc.headers else {})
    except (urllib.error.URLError, OSError) as exc:
        raise RequestTimeout(f"{url}: {exc}") from exc


def _split(result):
    """A transport answers (status, body) or (status, body, headers)."""
    if len(result) == 3:
        status, body, headers = result
        return status, body, _header_map(headers)
    status, body = result
    return status, body, {}


def _header_map(headers) -> dict:
    return {str(key).lower(): str(value) for key, value in dict(headers or {}).items()}


def _endpoint(spec: dict, model: str, config: dict | None = None,
              environ=None) -> str:
    """Fill the endpoint template: {model} from the call, the rest from config or the environment."""
    template = spec["endpoint"]
    values = {"model": model}
    values.update({name: value for name, value in (spec.get("config") or {}).items()})
    values.update({name: value for name, value in (config or {}).items()})
    environ = os.environ if environ is None else environ
    try:
        fields = [field for _, field, _, _ in string.Formatter().parse(template) if field]
    except ValueError as exc:
        raise ProviderConfiguration(
            f"{spec['id']}: the endpoint {template!r} cannot be read as a template ({exc})") from exc
    for field in fields:
        if values.get(field):
            continue
        env_name = (spec.get("config_env") or {}).get(field, field)
        value = environ.get(env_name)
        if value:
            values[field] = value
            continue
        raise ProviderConfiguration(
            f"{spec['id']}: the endpoint needs {field} and neither the provider's own config "
            f"nor {env_name} in the environment sets it")
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError) as exc:
        raise ProviderConfiguration(
            f"{spec['id']}: the endpoint {template!r} could not be filled ({exc})") from exc


def _headers(spec: dict, key: str) -> dict:
    headers = {"Content-Type": "application/json"}
    headers[spec["auth"]["header"]] = spec["auth"]["shape"].replace(
        spec["auth"]["shape"][spec["auth"]["shape"].find("<"):], key)
    return headers


def _message(body: str) -> str:
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return body[:200]
    if not isinstance(data, dict):
        return body[:200]
    error = data.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("status") or data.get("message") or "")
    if isinstance(error, str):
        return error
    return str(data.get("message") or "")


def _duration(text: str):
    """``1m30s`` and ``20s`` as seconds, or None."""
    match = _DURATION.fullmatch(text)
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (float(group) if group else 0.0 for group in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _seconds(value, now: datetime | None = None):
    """A header value as a number of seconds from now, or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    duration = _duration(text)
    if duration is not None:
        return duration
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())


def _reset_at(headers: dict, now: datetime | None = None):
    """The window reset the provider announced in a header, or None."""
    now = now or datetime.now(timezone.utc)
    for name in RESET_HEADERS:
        raw = headers.get(name)
        if raw in (None, ""):
            continue
        text = str(raw).strip()
        if text.isdigit() and len(text) >= 9:
            return datetime.fromtimestamp(int(text), tz=timezone.utc)
        seconds = _seconds(text, now)
        if seconds is None:
            continue
        return now + timedelta(seconds=seconds)
    return None


def _rate_limited(provider: str, message: str, headers: dict, now: datetime | None = None):
    """Raise the right typed error for a 429: a cooldown, or the window spent."""
    now = now or datetime.now(timezone.utc)
    retry_after = _seconds(headers.get("retry-after"), now)
    reset_at = _reset_at(headers, now)
    text = message.lower()
    if any(word in text for word in EXHAUSTION_WORDS):
        raise QuotaExhausted(f"{provider}: HTTP 429 {message}".strip(), reset_at=reset_at)
    if retry_after is not None:
        if retry_after <= MAX_COOLDOWN_SECONDS:
            raise RateLimited(f"{provider}: HTTP 429 {message}".strip(),
                              retry_after=retry_after)
        if reset_at is not None:
            raise QuotaExhausted(f"{provider}: HTTP 429 {message}".strip(), reset_at=reset_at)
        raise RateLimited(f"{provider}: HTTP 429 {message}".strip(),
                          retry_after=MAX_COOLDOWN_SECONDS)
    if reset_at is not None:
        raise QuotaExhausted(f"{provider}: HTTP 429 {message}".strip(), reset_at=reset_at)
    # a 429 that gives neither a retry hint nor a reset says nothing about when it
    # comes back, so it is read as the window's allowance being spent
    raise QuotaExhausted(f"{provider}: HTTP 429 {message}".strip())


def _raise_for_status(status: int, body: str, provider: str, headers: dict | None = None) -> None:
    if status == 200:
        return
    message = _message(body)
    if status in (401, 403):
        raise AuthFailed(f"{provider}: HTTP {status} {message}".strip())
    if status == 429:
        _rate_limited(provider, message, headers or {})
    raise ProviderError_(f"{provider}: HTTP {status} {message}".strip())


def openai_chat(spec: dict, *, prompt: str, model: str, key: str, timeout: float = 60,
                transport=None, config: dict | None = None, environ=None) -> Completion:
    transport = transport or urllib_transport
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
    }).encode("utf-8")
    status, body, headers = _split(transport(
        _endpoint(spec, model, config=config, environ=environ),
        _headers(spec, key), payload, timeout))
    _raise_for_status(status, body, spec["id"], headers)
    try:
        data = json.loads(body)
        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise BadResponse(f"{spec['id']}: cannot read the answer ({exc})") from exc
    if not isinstance(text, str) or not text.strip():
        raise BadResponse(f"{spec['id']}: the answer is empty")
    return Completion(text=text, provider=spec["id"], model=model,
                      tokens_in=usage.get("prompt_tokens"),
                      tokens_out=usage.get("completion_tokens"), raw_headers=headers)


def gemini_generate(spec: dict, *, prompt: str, model: str, key: str, timeout: float = 60,
                    transport=None, config: dict | None = None, environ=None) -> Completion:
    transport = transport or urllib_transport
    payload = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }).encode("utf-8")
    status, body, headers = _split(transport(
        _endpoint(spec, model, config=config, environ=environ),
        _headers(spec, key), payload, timeout))
    _raise_for_status(status, body, spec["id"], headers)
    try:
        data = json.loads(body)
        candidate = (data.get("candidates") or [])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(str(part.get("text") or "") for part in parts)
        usage = data.get("usageMetadata") or {}
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise BadResponse(f"{spec['id']}: cannot read the answer ({exc})") from exc
    if not text.strip():
        raise BadResponse(f"{spec['id']}: the answer is empty")
    return Completion(text=text, provider=spec["id"], model=model,
                      tokens_in=usage.get("promptTokenCount"),
                      tokens_out=usage.get("candidatesTokenCount"), raw_headers=headers)


ADAPTERS = {"openai_chat": openai_chat, "gemini_generate": gemini_generate}


def call(spec: dict, *, prompt: str, model: str, key: str, timeout: float = 60,
         transport=None, config: dict | None = None, environ=None) -> Completion:
    adapter = ADAPTERS.get(spec.get("adapter"))
    if adapter is None:
        raise BadResponse(f"no adapter named {spec.get('adapter')!r} for {spec.get('id')}")
    return adapter(spec, prompt=prompt, model=model, key=key, timeout=timeout,
                   transport=transport, config=config, environ=environ)
