"""Price-table scenarios from specs/cost-accounting (no app, no database)."""

from decimal import Decimal
from pathlib import Path

import pytest

from tests.fakes import PRICES_FILE
from tokensaver.accounting.prices import (
    PriceTable,
    PriceTableError,
    UnknownPriceProfileError,
    UnpricedModelError,
    projected_cost,
)

PROFILE = "claude-list-2026-12"


@pytest.fixture
def prices() -> PriceTable:
    return PriceTable.load(PRICES_FILE, PROFILE)


def test_projected_cost_from_the_price_table(prices: PriceTable) -> None:
    price = prices.price_for("llama3.2:3b")

    cost = projected_cost(price, 1_000, 200, 500)

    assert price.model == "claude-sonnet-5-5"
    assert (price.input, price.cache_read, price.output) == (
        Decimal("2.0"),
        Decimal("0.1"),
        Decimal("10.0"),
    )
    assert cost == Decimal("0.00662")
    assert prices.profile == PROFILE


def test_a_listed_claude_model_is_priced_as_itself(prices: PriceTable) -> None:
    assert "claude-haiku-5-5" not in prices.stand_in

    price = prices.price_for("claude-haiku-5-5")

    assert price.model == "claude-haiku-5-5"
    assert projected_cost(price, 1_000, 0, 1_000) == Decimal("0.0006")


def test_unknown_profile_is_rejected_by_the_loader() -> None:
    with pytest.raises(UnknownPriceProfileError, match="no-such-profile"):
        PriceTable.load(PRICES_FILE, "no-such-profile")


def test_unpriced_model_error_names_model_and_profile(prices: PriceTable) -> None:
    with pytest.raises(UnpricedModelError) as info:
        prices.price_for("mistral:7b")

    assert "mistral:7b" in str(info.value)
    assert PROFILE in str(info.value)


def test_stand_in_without_prices_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "prices.yaml"
    path.write_text(
        "profiles:\n  p:\n    stand_in: {'a:1b': missing}\n    models: {}\n"
    )

    with pytest.raises(PriceTableError, match="missing"):
        PriceTable.load(path, "p")


@pytest.mark.parametrize(
    ("input_tokens", "cached", "output"), [(-1, 0, 0), (10, 11, 0), (0, 0, -5)]
)
def test_impossible_token_counts_are_rejected(
    prices: PriceTable, input_tokens: int, cached: int, output: int
) -> None:
    with pytest.raises(ValueError):
        projected_cost(prices.price_for("llama3.2:3b"), input_tokens, cached, output)


# --- add-prompt-caching ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "read_ratio"),
    [("claude-sonnet-5-5", Decimal("0.05")), ("claude-haiku-5-5", Decimal("0.1"))],
)
def test_cache_rates_follow_claude_list_price_ratios(
    prices: PriceTable, model: str, read_ratio: Decimal
) -> None:
    """The ratios the reviewer confirmed on the live Claude docs on 2026-12-18."""
    price = prices.price_for(model)

    assert price.cache_write == price.input * Decimal("1.25")
    assert price.cache_write_1h == price.input * 2
    assert price.cache_read == price.input * read_ratio
    assert price.min_cache_tokens == 512


@pytest.mark.parametrize(
    "missing", ["cache_write", "cache_write_1h", "cache_read", "min_cache_tokens"]
)
def test_a_model_missing_a_cache_field_is_rejected(
    tmp_path: Path, missing: str
) -> None:
    rates = {
        "input": 1,
        "output": 2,
        "cache_read": 0.1,
        "cache_write": 1.25,
        "cache_write_1h": 2,
        "min_cache_tokens": 512,
    }
    del rates[missing]
    path = tmp_path / "prices.yaml"
    path.write_text(f"profiles:\n  p:\n    models:\n      m: {rates}\n")

    with pytest.raises(PriceTableError, match=missing):
        PriceTable.load(path, "p")


@pytest.mark.parametrize("value", [0, -1, 1.5, "512", True])
def test_min_cache_tokens_must_be_a_positive_integer(
    tmp_path: Path, value: object
) -> None:
    path = tmp_path / "prices.yaml"
    path.write_text(
        "profiles:\n  p:\n    models:\n      m: {input: 1, output: 2, cache_read: 0.1, "
        f"cache_write: 1.25, cache_write_1h: 2, min_cache_tokens: {value!r}}}\n"
    )

    with pytest.raises(PriceTableError, match="min_cache_tokens"):
        PriceTable.load(path, "p")
