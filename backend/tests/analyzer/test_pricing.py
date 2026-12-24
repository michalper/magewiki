from decimal import Decimal

from app.analyzer.pricing import compute_cost_usd, estimate_cost_usd
from app.config import settings


def test_compute_cost_usd_for_a_known_model():
    cost = compute_cost_usd("anthropic/claude-haiku-5-5", tokens_in=1_000_000, tokens_out=1_000_000)
    assert cost == Decimal("6.00")


def test_an_unknown_model_counts_towards_the_budget(monkeypatch):
    assert compute_cost_usd("some/unpriced-model", tokens_in=1_000_000, tokens_out=1_000_000) == 6
    monkeypatch.setattr(settings, "llm_unpriced_model_usd_per_mtok", 0)
    assert compute_cost_usd("some/unpriced-model", tokens_in=1_000_000, tokens_out=1_000_000) == 0


def test_an_ollama_model_is_free():
    assert compute_cost_usd("ollama/my-own-model", tokens_in=1_000_000, tokens_out=1_000_000) == 0


def test_estimate_cost_usd_knows_the_prices_of_common_models():
    assert estimate_cost_usd("openai/gpt-4o-mini", 1_000_000, 1_000_000) == Decimal("0.75")


def test_estimate_cost_usd_uses_the_assumed_price_for_a_model_without_one():
    assert estimate_cost_usd("some/unpriced-model", 1_000_000, 0) == 3
