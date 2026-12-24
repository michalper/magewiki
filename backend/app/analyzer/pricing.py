from decimal import Decimal
from typing import Any

import litellm

from app.config import settings
from app.runtime_config import OLLAMA_PREFIXES

# Fallback price table, used only when litellm.completion_cost() doesn't return a
# usable positive number for the configured model (chat or embedding — the same
# function and table serve both, since embeddings just always have tokens_out=0).
# Prices are USD per million tokens; check against each provider's current pricing
# page before trusting this for a new model — litellm's own cost table is the
# primary source of truth.
MODEL_PRICES_USD_PER_MTOK: dict[str, dict[str, Decimal]] = {
    "anthropic/claude-haiku-5-5": {"input": Decimal("1.00"), "output": Decimal("5.00")},
    "anthropic/claude-sonnet-5-5": {"input": Decimal("3.00"), "output": Decimal("15.00")},
    "openai/text-embedding-3-small": {"input": Decimal("0.02"), "output": Decimal("0.00")},
}


def compute_cost_usd(model: str, tokens_in: int, tokens_out: int) -> Decimal:
    if model.startswith(OLLAMA_PREFIXES):
        return Decimal(0)
    prices = MODEL_PRICES_USD_PER_MTOK.get(model)
    if prices is None:
        # Counted as $0, such a model would never reach the monthly budget.
        assumed = Decimal(str(settings.llm_unpriced_model_usd_per_mtok))
        return Decimal(tokens_in + tokens_out) * assumed / Decimal(1_000_000)
    return (Decimal(tokens_in) * prices["input"] + Decimal(tokens_out) * prices["output"]) / Decimal(1_000_000)


def resolve_llm_cost(response: Any, model: str, tokens_in: int, tokens_out: int) -> Decimal:
    """litellm.completion_cost() first, falling back to the price table above
    when it raises or returns nothing usable (e.g. an unrecognized model) --
    cost computation must never block a call whose real work already
    succeeded. Shared by every cost-tracking choke point (chat, analysis,
    embeddings, query rewriting, reranking) so this fallback logic lives in
    exactly one place; each call site still records its own metrics/cache
    row immediately after, since those are deliberately kept per-choke-point.
    """
    try:
        raw_cost = litellm.completion_cost(completion_response=response)
        cost = Decimal(str(raw_cost)) if raw_cost is not None else None
    except Exception:  # noqa: BLE001 - cost computation must never block the caller
        cost = None
    # A legitimately reported cost of exactly 0 (e.g. a free-tier or cached
    # completion) must not be treated the same as "no cost info at all" --
    # `if not cost` conflated the two and silently overstated spend by
    # recomputing a nonzero cost from token counts on top of a real $0
    # response. Only a missing/negative value falls back to the price table.
    if cost is None or cost < 0:
        cost = compute_cost_usd(model, tokens_in, tokens_out)
    return cost


def estimate_cost_usd(model: str, tokens_in: int, tokens_out: int) -> Decimal:
    """The cost of a call whose response never arrived in full, from token counts."""
    try:
        cost_in, cost_out = litellm.cost_per_token(
            model=model, prompt_tokens=tokens_in, completion_tokens=tokens_out
        )
    except Exception:  # noqa: BLE001 - litellm raises for a model it has no price for
        return compute_cost_usd(model, tokens_in, tokens_out)
    return Decimal(str(cost_in + cost_out))
