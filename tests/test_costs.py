"""Prices, per-episode cost, and how a run's time and cost add up across resumes."""

from tweval import costs
from tweval.runner import _billed_delta, _timing_and_cost


def test_an_episode_is_priced_by_kind_of_token():
    pricing = costs.Pricing(input=0.08e-6, output=0.2e-6, cache_read=0.02e-6, source="test")
    tokens = {"input": 1_000_000, "cacheRead": 2_000_000, "output": 500_000, "total": 3_500_000}
    assert round(costs.episode_cost(tokens, pricing), 6) == round(0.08 + 0.04 + 0.10, 6)
    assert pricing.per_million() == {
        "input": 0.08,
        "output": 0.2,
        "cache_read": 0.02,
        "source": "test",
    }


def test_a_model_on_this_machine_costs_nothing_and_needs_no_network():
    assert costs.fetch_pricing("llama.cpp", "anything") is costs.ON_DEVICE
    assert costs.episode_cost({"input": 10**9, "output": 10**9}, costs.ON_DEVICE) == 0.0
    assert costs.episode_cost({"input": 10**9}, None) == 0.0
    assert costs.key_usage_usd("llama.cpp", "key") is None
    assert costs.key_usage_usd("openrouter", None) is None


def test_the_bill_is_the_difference_in_the_keys_usage():
    assert _billed_delta(1.25, 1.75) == 0.5
    assert _billed_delta(None, 1.75) is None
    assert _billed_delta(1.25, None) is None


class _Episode:
    def __init__(self, wall_ms: int, cost_usd: float) -> None:
        self.wall_ms, self.cost_usd = wall_ms, cost_usd


def test_time_and_cost_add_up_across_a_resume():
    records = [_Episode(30_000, 0.01), _Episode(90_000, 0.02)]
    previous = {
        "timing": {"elapsed_seconds": 100.0},
        "cost": {"billed_usd": 0.02, "price_per_million_tokens": {"input": 0.08}},
    }
    timing, cost = _timing_and_cost(records, previous, elapsed=50.0, pricing=None, billed=0.015)
    assert timing == {"elapsed_seconds": 150.0, "episode_seconds": 120.0, "attempts": 2}
    assert cost["estimated_usd"] == 0.03
    assert cost["billed_usd"] == 0.035
    assert cost["price_per_million_tokens"] == {"input": 0.08}, "kept when prices were not read"
