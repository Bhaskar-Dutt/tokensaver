"""Typed settings read from the environment and `.env`.

Secrets and model names live here and nowhere else in the code.
"""

import base64
import binascii
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from tokensaver.accounting.prices import CacheTTL

MAX_USAGE_WRITE_TIMEOUT_S = 5.0
ENCRYPTION_KEY_BYTES = 32
MIN_SALT_CHARS = 32


def decode_key(text: str) -> bytes | None:
    """The bytes of a URL-safe base64 key of exactly 32 bytes, or None if it is not one."""
    try:
        raw = base64.urlsafe_b64decode(text.strip().encode("ascii"))
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return None
    return raw if len(raw) == ENCRYPTION_KEY_BYTES else None


# What Ollama accepts for keep_alive: whole seconds (-1 = forever, 0 = unload at once), or a
# Go duration such as 30m, 1h30m or 1.5h.
_GO_DURATION = r"(?:0|(?:(?:\d+(?:\.\d*)?|\.\d+)(?:ns|us|µs|μs|ms|s|m|h))+)"
KEEP_ALIVE = re.compile(rf"-?(?:\d+|{_GO_DURATION})")

# Who shares projected prompt-cache entries: every tenant (one Claude workspace), or nobody.
type PromptCacheScope = Literal["workspace", "tenant"]


def _one_of(value: Any, allowed: tuple[str, ...], variable: str) -> Any:
    """Reject `value` unless it is one of `allowed`, naming the environment variable."""
    if value not in allowed:
        choices = " or ".join(f"'{a}'" for a in allowed)
        raise ValueError(f"{variable} must be {choices} (got {value!r})")
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # .env also holds settings for later changes (judge, embeddings, prices).
        extra="ignore",
        # Errors name the variable but never echo its value: some settings are secrets.
        hide_input_in_errors=True,
    )

    database_url: str
    redis_url: str

    provider: Literal["ollama", "claude"] = "ollama"
    ollama_base_url: str
    # How long Ollama keeps the model loaded after each call; replaces any client value.
    ollama_keep_alive: str = "30m"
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

    # Projected Claude prompt cache (add-prompt-caching).
    prompt_cache_ttl: CacheTTL = "5m"
    prompt_cache_scope: PromptCacheScope = "workspace"
    # Longest one prompt-cache store call may take before the request goes ahead uncached.
    prompt_cache_timeout_s: float = Field(default=0.5, gt=0.0)

    # Live-data bypass (add-live-data-bypass). The one shared embedding encoder is built from
    # EMBEDDING_MODEL; without it, every request is treated as live (the fail-safe side).
    embedding_model: str | None = None
    # The gateway's own device. One short query at a time is as fast on the CPU as on mps and
    # takes about 1 GB less memory; the data scripts keep EMBEDDING_DEVICE (mps) for batches.
    gateway_embedding_device: str = "cpu"
    live_data_model: Path = Path("models/live_data/classifier.json")
    # The English vocabulary that gates the non-English rule; missing, every request is live.
    live_data_vocabulary: Path = Path("models/live_data/english_vocabulary.json")
    # Overrides the threshold saved in the model file when set.
    live_data_threshold: float | None = None
    # Longest the live/static decision may take before the request is treated as live.
    live_data_timeout_s: float = Field(default=0.5, gt=0.0)

    # Signed customer identity (add-live-account-context). Off by default: no request can then carry
    # a customer, and customer headers get 401. Both secrets live in .env only, never .env.example.
    customer_signing_enabled: bool = False
    # 32 random bytes, URL-safe base64: encrypts the tenants' signing secrets at rest (AES-256-GCM).
    customer_signing_key_encryption_key: SecretStr | None = None
    # Keys the customer hash logged instead of a customer id; at least 32 characters.
    customer_id_hash_salt: SecretStr | None = None
    # Live account context: the gateway's mock account service and its lookup limit.
    account_lookup_timeout_s: float = Field(default=0.5, gt=0.0)
    account_service_seed: int = 7
    account_service_customers: int = Field(default=50, ge=1, le=9_999)
    live_account_records_file: Path = Path("config/live_account_records.yaml")

    @field_validator(
        "customer_signing_key_encryption_key", "customer_id_hash_salt", mode="before"
    )
    @classmethod
    def _empty_secret_is_unset(cls, value: Any) -> Any:
        # .env.example leaves both empty; an empty value means "not set".
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("customer_signing_key_encryption_key")
    @classmethod
    def _encryption_key_is_32_bytes(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and decode_key(value.get_secret_value()) is None:
            raise ValueError(
                "CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY must be the URL-safe base64 of exactly "
                "32 random bytes"
            )
        return value

    @field_validator("customer_id_hash_salt")
    @classmethod
    def _salt_is_long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_SALT_CHARS:
            raise ValueError(
                f"CUSTOMER_ID_HASH_SALT must have at least {MIN_SALT_CHARS} characters"
            )
        return value

    @model_validator(mode="after")
    def _signing_needs_its_secrets(self) -> "Settings":
        if self.customer_signing_enabled:
            for name, value in (
                (
                    "CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY",
                    self.customer_signing_key_encryption_key,
                ),
                ("CUSTOMER_ID_HASH_SALT", self.customer_id_hash_salt),
            ):
                if value is None:
                    raise ValueError(
                        f"{name} must be set in .env when CUSTOMER_SIGNING_ENABLED is true"
                    )
        return self

    def encryption_key(self) -> bytes | None:
        """The 32-byte key that encrypts signing secrets, or None when unset."""
        key = self.customer_signing_key_encryption_key
        return None if key is None else decode_key(key.get_secret_value())

    @field_validator("ollama_keep_alive")
    @classmethod
    def _ollama_duration(cls, value: str) -> str:
        if not KEEP_ALIVE.fullmatch(value):
            raise ValueError(
                "OLLAMA_KEEP_ALIVE must be whole seconds (-1 = forever) or a duration such "
                f"as 30m, 1h or 1h30m (got {value!r})"
            )
        return value

    @field_validator("prompt_cache_ttl", mode="before")
    @classmethod
    def _known_prompt_cache_ttl(cls, value: Any) -> Any:
        return _one_of(value, get_args(CacheTTL.__value__), "PROMPT_CACHE_TTL")

    @field_validator("prompt_cache_scope", mode="before")
    @classmethod
    def _known_prompt_cache_scope(cls, value: Any) -> Any:
        return _one_of(
            value, get_args(PromptCacheScope.__value__), "PROMPT_CACHE_SCOPE"
        )

    @field_validator("live_data_threshold")
    @classmethod
    def _threshold_is_a_probability(cls, value: float | None) -> float | None:
        # `not (0 <= value <= 1)` also rejects NaN.
        if value is not None and not 0 <= value <= 1:
            raise ValueError(
                f"LIVE_DATA_THRESHOLD must be between 0 and 1 (got {value})"
            )
        return value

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
