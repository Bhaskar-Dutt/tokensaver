"""The price table (`config/prices.yaml`) and projected cost.

Local models are free to run. Their token counts are priced as the Claude model they stand in
for, so every cost here is a "projected cost at Claude list prices", never money spent.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

PER_MILLION = Decimal(1_000_000)
RATE_KEYS = ("input", "output", "cache_read")


class PriceTableError(ValueError):
    """The price file or profile is unusable."""


class UnknownPriceProfileError(PriceTableError):
    def __init__(self, profile: str, path: Path) -> None:
        super().__init__(f"price profile '{profile}' is not defined in {path}")
        self.profile = profile


class UnpricedModelError(PriceTableError):
    def __init__(self, model: str, profile: str) -> None:
        super().__init__(
            f"model '{model}' has no stand-in and no prices in price profile '{profile}'"
        )
        self.model = model
        self.profile = profile


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens for the Claude model a request is priced as."""

    model: str
    input: Decimal
    output: Decimal
    cache_read: Decimal


@dataclass(frozen=True)
class PriceTable:
    profile: str
    stand_in: Mapping[str, str]
    models: Mapping[str, ModelPrice]

    @classmethod
    def load(cls, path: Path, profile: str) -> "PriceTable":
        try:
            document = yaml.safe_load(path.read_text())
        except OSError as exc:
            raise PriceTableError(f"cannot read price file {path}: {exc}") from exc
        profiles = document.get("profiles") if isinstance(document, dict) else None
        if not isinstance(profiles, dict):
            raise PriceTableError(f"{path} has no 'profiles' mapping")
        entry = profiles.get(profile)
        if not isinstance(entry, dict):
            raise UnknownPriceProfileError(profile, path)

        models = {
            name: _model_price(name, rates, profile)
            for name, rates in (entry.get("models") or {}).items()
        }
        stand_in = {str(k): str(v) for k, v in (entry.get("stand_in") or {}).items()}
        for local, target in stand_in.items():
            if target not in models:
                raise PriceTableError(
                    f"price profile '{profile}': '{local}' stands in for '{target}', "
                    "which has no prices"
                )
        return cls(profile=profile, stand_in=stand_in, models=models)

    def price_for(self, model: str) -> ModelPrice:
        """The stand-in's prices, else the model's own, else `UnpricedModelError`."""
        priced_as = self.stand_in.get(model, model)
        try:
            return self.models[priced_as]
        except KeyError:
            raise UnpricedModelError(model, self.profile) from None


def _model_price(name: str, rates: Any, profile: str) -> ModelPrice:
    if not isinstance(rates, dict) or any(key not in rates for key in RATE_KEYS):
        raise PriceTableError(
            f"price profile '{profile}': '{name}' needs {', '.join(RATE_KEYS)} rates"
        )
    # Via str(): YAML floats like 0.10 become Decimal("0.1"), not a binary approximation.
    return ModelPrice(
        model=name,
        input=Decimal(str(rates["input"])),
        output=Decimal(str(rates["output"])),
        cache_read=Decimal(str(rates["cache_read"])),
    )


def projected_cost(
    price: ModelPrice,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
    cache_hit: bool = False,
) -> Decimal:
    """Projected USD: uncached input, cached prefix and output, each at its own rate.

    A cache hit costs exactly 0 whatever its token counts.
    """
    if min(input_tokens, cached_input_tokens, output_tokens) < 0:
        raise ValueError("token counts must be 0 or more")
    if cached_input_tokens > input_tokens:
        raise ValueError("cached-prefix tokens cannot exceed input tokens")
    if cache_hit:
        return Decimal(0)
    uncached = input_tokens - cached_input_tokens
    total = (
        uncached * price.input
        + cached_input_tokens * price.cache_read
        + output_tokens * price.output
    )
    return total / PER_MILLION
