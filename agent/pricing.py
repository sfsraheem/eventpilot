"""Token prices for the cost budget, in USD per million tokens (input, output).

Source: Anthropic list prices (claude-api reference, cached 2026-11-03). Haiku 5.5's price
applies to prompts up to 100K tokens; ours are ~4K. Update this table when prices change.
"""

PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    if model not in PRICES_PER_MTOK:
        # Fail closed: an unknown price would make the cost budget silently useless.
        raise ValueError(f"no price for model '{model}'; add it to agent/pricing.py")
    price_in, price_out = PRICES_PER_MTOK[model]
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000
