from decimal import Decimal

from app.analyzer.pricing import compute_cost_usd, estimate_cost_usd


def test_compute_cost_usd_for_a_known_model():
    cost = compute_cost_usd("anthropic/claude-haiku-5-5", tokens_in=1_000_000, tokens_out=1_000_000)
    assert cost == Decimal("6.00")


def test_compute_cost_usd_is_zero_for_an_unknown_model():
    assert compute_cost_usd("some/unpriced-model", tokens_in=1000, tokens_out=1000) == Decimal(0)


def test_estimate_cost_usd_knows_the_prices_of_common_models():
    assert estimate_cost_usd("openai/gpt-4o-mini", 1_000_000, 1_000_000) == Decimal("0.75")


def test_estimate_cost_usd_is_zero_for_a_model_without_a_price():
    assert estimate_cost_usd("some/unpriced-model", 1000, 1000) == 0
