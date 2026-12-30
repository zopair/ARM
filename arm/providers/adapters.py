"""The two request shapes every registry entry uses.

``openai_chat`` covers every provider that speaks the OpenAI chat-completions
API, which is all of them but Gemini: Groq, Cohere (its compatibility endpoint),
Cloudflare Workers AI (its OpenAI-compatible endpoint) and OpenRouter.
``gemini_generate`` covers Gemini's own REST shape.

An adapter does one thing: send a prompt, return a :class:`Completion`, and raise
a typed error when it cannot. It does not retry, switch provider, or judge the
answer; that belongs to the rotation and the harness.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from arm.providers.contract import (AuthFailed, BadResponse, Completion, ProviderError_,
                                    QuotaExhausted, RequestTimeout)


def urllib_transport(url, headers, payload, timeout):
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        raise RequestTimeout(f"{url}: {exc}") from exc


def _endpoint(spec: dict, model: str) -> str:
    return spec["endpoint"].format(model=model)


def _headers(spec: dict, key: str) -> dict:
    headers = {"Content-Type": "application/json"}
    headers[spec["auth"]["header"]] = spec["auth"]["shape"].replace(
        spec["auth"]["shape"][spec["auth"]["shape"].find("<"):], key)
    return headers


def _raise_for_status(status: int, body: str, provider: str) -> None:
    if status == 200:
        return
    message = ""
    try:
        data = json.loads(body)
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            message = str(error.get("message") or error.get("status") or "")
        elif isinstance(error, str):
            message = error
        elif isinstance(data, dict):
            message = str(data.get("message") or "")
    except json.JSONDecodeError:
        message = body[:200]
    if status in (401, 403):
        raise AuthFailed(f"{provider}: HTTP {status} {message}".strip())
    if status == 429:
        raise QuotaExhausted(f"{provider}: HTTP 429 {message}".strip())
    raise ProviderError_(f"{provider}: HTTP {status} {message}".strip())


def openai_chat(spec: dict, *, prompt: str, model: str, key: str, timeout: float = 60,
                transport=None) -> Completion:
    transport = transport or urllib_transport
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
    }).encode("utf-8")
    status, body = transport(_endpoint(spec, model), _headers(spec, key), payload, timeout)
    _raise_for_status(status, body, spec["id"])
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
                      tokens_out=usage.get("completion_tokens"))


def gemini_generate(spec: dict, *, prompt: str, model: str, key: str, timeout: float = 60,
                    transport=None) -> Completion:
    transport = transport or urllib_transport
    payload = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
    }).encode("utf-8")
    status, body = transport(_endpoint(spec, model), _headers(spec, key), payload, timeout)
    _raise_for_status(status, body, spec["id"])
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
                      tokens_out=usage.get("candidatesTokenCount"))


ADAPTERS = {"openai_chat": openai_chat, "gemini_generate": gemini_generate}


def call(spec: dict, *, prompt: str, model: str, key: str, timeout: float = 60,
         transport=None) -> Completion:
    adapter = ADAPTERS.get(spec.get("adapter"))
    if adapter is None:
        raise BadResponse(f"no adapter named {spec.get('adapter')!r} for {spec.get('id')}")
    return adapter(spec, prompt=prompt, model=model, key=key, timeout=timeout, transport=transport)
