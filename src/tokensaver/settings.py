"""Typed settings read from the environment and `.env`.

Secrets and model names live here and nowhere else in the code.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
