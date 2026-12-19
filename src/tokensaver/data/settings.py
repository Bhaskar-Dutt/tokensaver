"""Settings for the data pipeline, read from the environment and `.env`.

Only the embedding settings: the data scripts need no database, Redis or provider settings, so they do not
load the gateway's `Settings`.
"""

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MAX_EMBEDDING_BATCH_SIZE = 32


class DataSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    embedding_model: str
    embedding_device: str = "mps"
    embedding_batch_size: int = MAX_EMBEDDING_BATCH_SIZE

    @field_validator("embedding_batch_size")
    @classmethod
    def _batch_size_within_limit(cls, value: int) -> int:
        if not 1 <= value <= MAX_EMBEDDING_BATCH_SIZE:
            raise ValueError(
                f"EMBEDDING_BATCH_SIZE must be between 1 and {MAX_EMBEDDING_BATCH_SIZE} (got {value})"
            )
        return value

    @field_validator("embedding_model")
    @classmethod
    def _model_named(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("EMBEDDING_MODEL must name a model")
        return value
