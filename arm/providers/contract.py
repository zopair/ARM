"""The one contract every model provider adapter implements.

An adapter takes a prompt and a model name and returns a :class:`Completion`.
Nothing else: no planning, no judging, no retries of its own. A failure is a
typed error, so the rotation can tell a spent quota from a bad key from a slow
provider without reading prose.
"""

from __future__ import annotations

from dataclasses import dataclass, field


class ProviderError_(RuntimeError):
    """Base class for every typed provider error."""

    kind = "provider"


class QuotaExhausted(ProviderError_):
    """The provider's quota or rate limit for this window is spent."""

    kind = "quota"


class AuthFailed(ProviderError_):
    """The key is missing, wrong, or not allowed to use this model."""

    kind = "auth"


class RequestTimeout(ProviderError_):
    """The provider did not answer in time."""

    kind = "timeout"


class BadResponse(ProviderError_):
    """The provider answered, but not with something the adapter can read."""

    kind = "bad_response"


@dataclass
class Completion:
    text: str
    provider: str
    model: str
    calls: int = 1
    tokens_in: int | None = None
    tokens_out: int | None = None
    raw_headers: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"provider": self.provider, "model": self.model, "calls": self.calls,
                "tokens_in": self.tokens_in, "tokens_out": self.tokens_out}
