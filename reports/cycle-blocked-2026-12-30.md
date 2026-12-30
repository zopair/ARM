# Cycle blocked by the provider's free limit

2026-12-30 23:07 EET, run 52839862649 on branch `feat/gen6-gap-closure-2026-12-30`:
the code-writing-layer job stopped in 25 seconds with the provider's own message.

> Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep
> going, or switch models. (`FreeUsageLimitError`, status 429, `retryAfterMs` 4016000)

That is about 67 minutes. Nothing was produced: no plan, no candidate, no
evaluation. The same run's `test (3.10)` and `test (3.12)` legs passed, which is
the CI proof for the three gap closures on this branch.

The free model answered again at 23:22 EET, so the cycle was retried by pushing
this note. If it is limited again, the next step is his decision, not another
retry: either wait for the reset, or connect a provider that is not on a free
tier.
