from datetime import date

import pytest

from app.llm.pricing import (
    PRICE_DATE,
    PRICES,
    Price,
    actual_cost_microusd,
    maximum_cost_microusd,
)


def test_known_prices():
    assert PRICE_DATE == date(2026, 12, 23)
    assert actual_cost_microusd("fake", "fake-1", input_tokens=3, output_tokens=2) == 7
    assert (
        actual_cost_microusd("anthropic", "claude-opus-5-6", input_tokens=3, output_tokens=2) == 52
    )


def test_round_up_fractional_microdollars(monkeypatch):
    monkeypatch.setitem(PRICES, ("test", "test-model"), Price(100_000, 200_000))
    assert actual_cost_microusd("test", "test-model", input_tokens=1, output_tokens=1) == 1
    assert actual_cost_microusd("test", "test-model", input_tokens=2, output_tokens=5) == 2
    assert actual_cost_microusd("test", "test-model", input_tokens=0, output_tokens=0) == 0


def test_maximum_counts_all_utf8_bytes_and_margin():
    result = maximum_cost_microusd(
        "fake",
        "fake-1",
        system="é",
        message="🧪",
        output_schema_json='{"a":1}',
        max_tokens=8,
    )
    assert result == 1024 + 2 + 4 + 7 + 16


@pytest.mark.parametrize("provider,model", [("fake", "unknown"), ("fake", "claude-opus-5-6")])
def test_unknown_model(provider, model):
    with pytest.raises(ValueError, match="no price"):
        actual_cost_microusd(provider, model, input_tokens=1, output_tokens=1)


@pytest.mark.parametrize("inputs,outputs", [(-1, 0), (0, -1)])
def test_negative_tokens(inputs, outputs):
    with pytest.raises(ValueError, match="nonnegative"):
        actual_cost_microusd("fake", "fake-1", input_tokens=inputs, output_tokens=outputs)
