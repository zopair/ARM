"""The provider registry: plain data, so a new adapter is a new entry.

Every entry says which route it is (the vendor's own API, or an aggregator that
serves someone else's model for free), where the endpoint is, how the key
travels, the models ARM would use, the capacity the provider publishes, and the
page that capacity was read from, with the date.

Only providers with a real free route are listed. Two kinds of capacity are
marked honestly:

  capacity: {"limit": n, "unit": "requests", "window": "day"|"month"}
      a number of requests per window, read from the provider's own page.

  capacity: None
      the provider publishes no per-request free number ARM could read (for
      example it is only shown in a per-project dashboard). Such a provider is
      kept as a last resort, and the rotation says so when it picks one.

Two more keys matter to the rotation:

  budget: "id"
      the counter an entry draws on. Two entries that share one key and one
      published allowance share a budget id, so together they spend it once:
      groq and groq-qwen are one 100-requests-a-day allowance, not two.

  config_env: {"PLACEHOLDER": "ENV_VAR"}
      where a value the endpoint template needs comes from. Any placeholder
      other than {model} is filled from the entry's own config or from the named
      environment variable; when neither is set the provider is a typed
      configuration error and the rotation drops it, not the run.

This file is the extension point: add an entry, add a fixture for its response
shape, and the rotation picks it up.
"""

from __future__ import annotations

READ_ON_DATE = "2026-12-30"

PROVIDERS = [
    {
        "id": "groq",
        "route": "own_api",
        "vendor": "Groq",
        "adapter": "openai_chat",
        "endpoint": "https://api.groq.com/openai/v1/chat/completions",
        "auth": {"header": "Authorization", "shape": "Bearer <GROQ_API_KEY>"},
        "key_env": "GROQ_API_KEY",
        "budget": "groq",
        "models": {"build": "openai/gpt-oss-120b", "strong": "openai/gpt-oss-120b"},
        "capacity": {"limit": 100, "unit": "requests", "window": "day"},
        "capacity_text": "gpt-oss-120b: 10 requests a minute, 100 a day, 8K tokens a minute, 200K a day",
        "reset": "daily, rolling",
        "quality": 2,
        "source": {"url": "https://console.groq.com/docs/rate-limits", "date": READ_ON_DATE},
        "note": "the rate-limit page labels these the Developer plan base limits",
    },
    {
        "id": "groq-qwen",
        "route": "aggregator",
        "vendor": "Qwen, served by Groq",
        "adapter": "openai_chat",
        "endpoint": "https://api.groq.com/openai/v1/chat/completions",
        "auth": {"header": "Authorization", "shape": "Bearer <GROQ_API_KEY>"},
        "key_env": "GROQ_API_KEY",
        "budget": "groq",
        "models": {"build": "qwen/qwen3.8-27b", "strong": "qwen/qwen3.8-27b"},
        "capacity": {"limit": 100, "unit": "requests", "window": "day"},
        "capacity_text": "qwen3.8-27b: 10 requests a minute, 100 a day, 8K tokens a minute, 200K a day",
        "reset": "daily, rolling",
        "quality": 3,
        "source": {"url": "https://console.groq.com/docs/rate-limits", "date": READ_ON_DATE},
        "note": "Qwen is reached through Groq, not Alibaba DashScope: one key, one counter",
    },
    {
        "id": "cohere",
        "route": "own_api",
        "vendor": "Cohere",
        "adapter": "openai_chat",
        "endpoint": "https://api.cohere.ai/compatibility/v1/chat/completions",
        "auth": {"header": "Authorization", "shape": "Bearer <COHERE_API_KEY>"},
        "key_env": "COHERE_API_KEY",
        "models": {"build": "command-a-03-2025", "strong": "command-a-03-2025"},
        "capacity": {"limit": 1000, "unit": "requests", "window": "month"},
        "capacity_text": "trial keys: 1,000 API calls a month, 20 requests a minute on Command models",
        "reset": "monthly",
        "quality": 1,
        "source": {"url": "https://docs.cohere.com/docs/rate-limits", "date": READ_ON_DATE},
        "note": "the endpoint is Cohere's OpenAI-compatible one (docs.cohere.com/docs/compatibility-api)",
    },
    {
        "id": "cloudflare",
        "route": "own_api",
        "vendor": "Cloudflare Workers AI",
        "adapter": "openai_chat",
        "endpoint": "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1/chat/completions",
        "auth": {"header": "Authorization", "shape": "Bearer <CLOUDFLARE_API_TOKEN>"},
        "key_env": "CLOUDFLARE_API_TOKEN",
        "config_env": {"CLOUDFLARE_ACCOUNT_ID": "CLOUDFLARE_ACCOUNT_ID"},
        "models": {"build": "@cf/openai/gpt-oss-120b", "strong": "@cf/openai/gpt-oss-120b"},
        "capacity": None,
        "capacity_text": "Workers Free: 10,000 Neurons a day, reset 00:00 UTC; a Neuron is not a request",
        "reset": "daily at 00:00 UTC",
        "quality": 2,
        "source": {"url": "https://developers.cloudflare.com/workers-ai/platform/pricing/",
                   "date": READ_ON_DATE},
        "note": "the account id in the URL is filled from CLOUDFLARE_ACCOUNT_ID; the free allowance is in Neurons, so ARM cannot count it in requests",
    },
    {
        "id": "gemini",
        "route": "own_api",
        "vendor": "Google Gemini",
        "adapter": "gemini_generate",
        "endpoint": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        "auth": {"header": "x-goog-api-key", "shape": "<GEMINI_API_KEY>"},
        "key_env": "GEMINI_API_KEY",
        "models": {"build": "gemini-3.5-flash-lite", "strong": "gemini-3.5-flash"},
        "capacity": None,
        "capacity_text": "free tier is per project: requests a minute and a day, reset at midnight Pacific; the number is shown per model in the AI Studio dashboard",
        "reset": "daily at midnight Pacific",
        "quality": 1,
        "source": {"url": "https://ai.google.dev/gemini-api/docs/rate-limits", "date": READ_ON_DATE},
        "note": "the docs page no longer prints the chat-model free RPD; it points at the dashboard",
    },
    {
        "id": "openrouter",
        "route": "own_api",
        "vendor": "OpenRouter (free models)",
        "adapter": "openai_chat",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "auth": {"header": "Authorization", "shape": "Bearer <OPENROUTER_API_KEY>"},
        "key_env": "OPENROUTER_API_KEY",
        "models": {"build": "meta-llama/llama-3.3-70b-instruct:free", "strong": "meta-llama/llama-3.3-70b-instruct:free"},
        "capacity": None,
        "capacity_text": "free-model request caps, enforced per account and reported in X-Ratelimit-* headers; the page does not print the number",
        "reset": "per the X-Ratelimit headers",
        "quality": 3,
        "source": {"url": "https://openrouter.ai/docs/api-reference/limits", "date": READ_ON_DATE},
        "note": "a free model is one whose id ends :free; a paid model on the same key is not free",
    },
]

#: Providers that were on the list and are not in the registry, with the reason.
DROPPED = [
    {"vendor": "Cerebras", "reason": "its free trial needs a verified payment method and is $5 of credits that expire after 30 days; its own docs say there is no permanently free tier",
     "source": "https://inference-docs.cerebras.ai/support/rate-limits", "date": READ_ON_DATE},
    {"vendor": "SambaNova Cloud", "reason": "its Free plan says: add a payment method and purchase credits to run your first requests",
     "source": "https://cloud.sambanova.ai/plans", "date": READ_ON_DATE},
    {"vendor": "Z.ai (GLM)", "reason": "its pricing page prices the flash family (GLM-5.3-Flash at $0.15/$0.50 per 1M tokens); no free API tier is listed",
     "source": "https://docs.z.ai/guides/overview/pricing", "date": READ_ON_DATE},
    {"vendor": "Kimi", "reason": "the Cloudflare route needs paid billing (@cf/moonshotai/kimi-k2.6 is listed under models that require a paid billing method); no other free route was verified",
     "source": "https://developers.cloudflare.com/workers-ai/platform/pricing/", "date": READ_ON_DATE},
    {"vendor": "DeepSeek", "reason": "its own API is paid, and no free aggregator route was verified in this pass",
     "source": "", "date": READ_ON_DATE},
    {"vendor": "Perplexity", "reason": "no free API tier", "source": "", "date": READ_ON_DATE},
    {"vendor": "Manus, Lovable", "reason": "products, not model APIs", "source": "", "date": READ_ON_DATE},
    {"vendor": "Mistral, Together AI", "reason": "no free API usage", "source": "", "date": READ_ON_DATE},
]


def entries() -> list:
    return [dict(entry) for entry in PROVIDERS]


def find(provider_id: str):
    for entry in PROVIDERS:
        if entry["id"] == provider_id:
            return dict(entry)
    return None
