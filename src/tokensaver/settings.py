"""Typed settings read from the environment and `.env`.

Secrets and model names live here and nowhere else in the code.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MAX_USAGE_WRITE_TIMEOUT_S = 5.0


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # .env also holds settings for later changes (judge, embeddings, prices).
        extra="ignore",
    )

    database_url: str
    redis_url: str

    provider: Literal["ollama", "claude"] = "ollama"
    ollama_base_url: str
    large_model: str
    max_output_tokens: int = Field(default=256, gt=0)

    # Paid providers refuse to run while this is 0.
    max_spend_usd: float = Field(default=0.0, ge=0.0)

    request_timeout_s: float = Field(default=60.0, gt=0.0)
    model_loading_retry_delay_s: float = Field(default=3.0, ge=0.0)
    healthz_timeout_s: float = Field(default=2.0, gt=0.0)

    # Projected cost: token counts priced with this profile of the price file.
    price_profile: str
    prices_file: Path = Path("config/prices.yaml")
    # Longest a usage-log write (and the cleanup after a disconnected stream) may take.
    usage_write_timeout_s: float = 2.0

    @field_validator("usage_write_timeout_s")
    @classmethod
    def _usage_write_timeout_in_range(cls, value: float) -> float:
        # `not (0 < value <= 5)` also rejects NaN.
        if not 0 < value <= MAX_USAGE_WRITE_TIMEOUT_S:
            raise ValueError(
                "USAGE_WRITE_TIMEOUT_S must be greater than 0 and at most 5 seconds "
                f"(got {value}); 2-5 s is recommended"
            )
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
