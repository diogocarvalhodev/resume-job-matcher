"""Versioned prices and conservative estimates in integer micro-USD."""

from dataclasses import dataclass
from datetime import date

TOKENS_PER_MILLION = 1_000_000
INPUT_TOKEN_MARGIN = 1024
PRICE_DATE = date(2026, 12, 23)


@dataclass(frozen=True)
class Price:
    input_microusd_per_million: int
    output_microusd_per_million: int


PRICES = {
    ("fake", "fake-1"): Price(1_000_000, 2_000_000),
    ("anthropic", "claude-opus-5-6"): Price(4_000_000, 20_000_000),
}


def model_price(provider: str, model: str) -> Price:
    try:
        return PRICES[provider, model]
    except KeyError:
        raise ValueError("no price configured for provider and model") from None


def actual_cost_microusd(
    provider: str, model: str, *, input_tokens: int, output_tokens: int
) -> int:
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("token counts must be nonnegative")
    price = model_price(provider, model)
    total = (
        input_tokens * price.input_microusd_per_million
        + output_tokens * price.output_microusd_per_million
    )
    return (total + TOKENS_PER_MILLION - 1) // TOKENS_PER_MILLION


def maximum_cost_microusd(
    provider: str,
    model: str,
    *,
    system: str,
    message: str,
    output_schema_json: str,
    max_tokens: int,
) -> int:
    input_tokens = (
        len(system.encode("utf-8"))
        + len(message.encode("utf-8"))
        + len(output_schema_json.encode("utf-8"))
        + INPUT_TOKEN_MARGIN
    )
    return actual_cost_microusd(
        provider, model, input_tokens=input_tokens, output_tokens=max_tokens
    )
