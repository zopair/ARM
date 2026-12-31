"""Content-addressed memo for verified ruff/bandit gate outcomes.

A promoted tool's bytes passed the lint and security gates during the build
route. When that same tool is reused later in the same process, the recording
view can reuse the cached outcome instead of running ruff and bandit again.
Only all-passed outcomes are cached, keyed by the exact file bytes; a miss,
a non-passing outcome, or a malformed entry falls back to a fresh gate run.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

GATE_NAMES = ("ruff", "bandit")
VALID_STATUSES = ("passed", "failed", "not installed", "not run")
_PASSED = {"ruff": "passed", "bandit": "passed"}
_CACHE: dict[str, dict[str, str]] = {}


def digest(content) -> str:
    """Return the SHA-256 key for exact tool content (text, bytes, or a path)."""
    if isinstance(content, Path):
        data = content.read_bytes()
    elif isinstance(content, str):
        data = content.encode("utf-8")
    elif isinstance(content, bytes):
        data = content
    else:
        raise TypeError("content must be str, bytes or pathlib.Path")
    return hashlib.sha256(data).hexdigest()


def _normalise(statuses) -> dict[str, str]:
    if not isinstance(statuses, dict):
        raise ValueError("gate statuses must be a mapping")
    if set(statuses) != set(GATE_NAMES):
        raise ValueError("gate statuses must name exactly ruff and bandit")
    result = {}
    for name in GATE_NAMES:
        value = statuses[name]
        if value not in VALID_STATUSES:
            raise ValueError(f"invalid status for {name}: {value!r}")
        result[name] = value
    return result


def lookup(content) -> dict | None:
    """Return a copy of the cached passing outcomes, or None on any miss.

    A malformed or non-passing entry is dropped instead of trusted, so the
    caller falls back to running the gates again.
    """
    key = digest(content)
    entry = _CACHE.get(key)
    if entry is None:
        return None
    try:
        normalised = _normalise(entry)
    except ValueError:
        _CACHE.pop(key, None)
        return None
    if normalised != _PASSED:
        _CACHE.pop(key, None)
        return None
    return dict(normalised)


def remember(content, statuses) -> bool:
    """Cache only an all-passed result; invalidate any older entry otherwise.

    Returns True when the result was cached and False when a non-passing
    outcome removed (or did not create) an entry. Malformed input raises
    ValueError before the cache is changed.
    """
    normalised = _normalise(statuses)
    key = digest(content)
    if normalised != _PASSED:
        _CACHE.pop(key, None)
        return False
    _CACHE[key] = normalised
    return True


def forget(content) -> bool:
    """Drop one content entry; returns whether something was removed."""
    return _CACHE.pop(digest(content), None) is not None


def clear() -> None:
    _CACHE.clear()


def cache_size() -> int:
    return len(_CACHE)


def lookup_path(path) -> dict | None:
    """Look up a file's exact bytes; a missing file is a miss, not an error."""
    try:
        content = Path(path).read_bytes()
    except OSError:
        return None
    return lookup(content)


def remember_path(path, statuses) -> bool:
    """Record the outcome for the file's exact current bytes."""
    return remember(Path(path).read_bytes(), statuses)
