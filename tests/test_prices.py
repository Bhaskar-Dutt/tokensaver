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
