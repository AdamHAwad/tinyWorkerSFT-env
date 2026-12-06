"""What a run costs: the provider's prices, a cost per episode, and the provider's own bill.

Two numbers are kept, because they answer different questions.

- **Estimated cost** is computed here, per episode, from the token counts Pi reports and the
  provider's listed price per token. It can be broken down by task, by run, by anything.
- **Billed cost** is what the provider says the API key spent while the run was going: its
  usage counter read before and after. It is the truth, but it is one number for the whole
  invocation, and it includes anything else that used the same key in that window.

A model served on this machine has no per-token price, so both are zero and only time counts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

import httpx

OPENROUTER_API = "https://openrouter.ai/api/v1"
_HEADERS = {"User-Agent": "tweval/1.0"}


@dataclass(frozen=True)
class Pricing:
    """US dollars per token, by kind of token."""

    input: float = 0.0
    output: float = 0.0
    cache_read: float = 0.0
    source: str = "served on this machine: no per-token price"

    def per_million(self) -> dict[str, Any]:
        """The same prices per million tokens, as providers quote them."""
        prices = {k: round(v * 1_000_000, 6) for k, v in asdict(self).items() if k != "source"}
        return {**prices, "source": self.source}


ON_DEVICE = Pricing()


def fetch_pricing(provider: str, model_id: str, *, timeout: float = 30.0) -> Pricing | None:
    """The provider's listed prices for a model, or None if they could not be read.

    OpenRouter's model list is public, so this needs no key. A model with several hosts can be
    billed below the listed price; the billed cost shows what was actually charged.
    """
    if provider != "openrouter":
        return ON_DEVICE
    try:
        response = httpx.get(f"{OPENROUTER_API}/models", headers=_HEADERS, timeout=timeout)
        response.raise_for_status()
        listed = {m["id"]: m for m in response.json()["data"]}
        prices = listed[model_id]["pricing"]
        return Pricing(
            input=float(prices.get("prompt") or 0),
            output=float(prices.get("completion") or 0),
            cache_read=float(prices.get("input_cache_read") or prices.get("prompt") or 0),
            source=f"OpenRouter listed price for {model_id}",
        )
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return None


def episode_cost(tokens: Mapping[str, int], pricing: Pricing | None) -> float:
    """Estimated dollars for one episode. Pi counts cached prompt tokens apart from the rest."""
    if pricing is None:
        return 0.0
    return (
        tokens.get("input", 0) * pricing.input
        + tokens.get("cacheRead", 0) * pricing.cache_read
        + tokens.get("output", 0) * pricing.output
    )


def key_usage_usd(provider: str, api_key: str | None, *, timeout: float = 30.0) -> float | None:
    """Dollars the API key has spent in total, as the provider reports it, or None."""
    if provider != "openrouter" or not api_key:
        return None
    try:
        headers = {**_HEADERS, "Authorization": f"Bearer {api_key}"}
        response = httpx.get(f"{OPENROUTER_API}/key", headers=headers, timeout=timeout)
        response.raise_for_status()
        return float(response.json()["data"]["usage"])
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return None
