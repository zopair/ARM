"""The one contract every model provider adapter implements.

An adapter takes a prompt and a model name and returns a :class:`Completion`.
Nothing else: no planning, no judging, no retries of its own. A failure is a
typed error, so the rotation can tell a spent quota from a bad key from a slow
provider without reading prose.

A 429 is two different things and the rotation has to tell them apart: a burst
that clears in seconds (:class:`RateLimited`, a cooldown) and the window's
allowance being gone (:class:`QuotaExhausted`). Treating the first as the second
takes a provider out until the first of next month over one busy minute.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: the longest a provider is set aside for a 429 and then tried again in the
#: same run; a provider that asks for longer is retried after this
MAX_COOLDOWN_SECONDS = 300

#: what a 429 with no retry hint at all is set aside for
DEFAULT_COOLDOWN_SECONDS = 60


class ProviderError_(RuntimeError):
    """Base class for every typed provider error."""

    kind = "provider"


class QuotaExhausted(ProviderError_):
    """The provider's quota or rate limit for this window is spent."""

    kind = "quota"

    def __init__(self, message, reset_at=None):
        super().__init__(message)
        #: when the window resets, when the provider said so in a header
        self.reset_at = reset_at


class RateLimited(ProviderError_):
    """A 429 that clears on its own: the provider is out for a while, not for the window."""

    kind = "rate_limited"

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        #: the seconds the provider asked for, capped by the rotation
        self.retry_after = retry_after


class AuthFailed(ProviderError_):
    """The key is missing, wrong, or not allowed to use this model."""

    kind = "auth"


class RequestTimeout(ProviderError_):
    """The provider did not answer in time."""

    kind = "timeout"


class BadResponse(ProviderError_):
    """The provider answered, but not with something the adapter can read."""

    kind = "bad_response"


class ProviderConfiguration(ProviderError_):
    """The entry cannot be called as it stands: a value its endpoint needs is missing.

    Raised before any request is sent, so the rotation drops that provider and
    moves to the next one instead of the whole run dying on a KeyError.
    """

    kind = "config"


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
