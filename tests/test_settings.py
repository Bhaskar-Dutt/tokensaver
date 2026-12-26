from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.fakes import PRICES_FILE
from tokensaver.gateway.app import create_app
from tokensaver.settings import Settings, get_settings

ENV_EXAMPLE = Path(__file__).resolve().parents[1] / ".env.example"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Real environment variables would override the file under test.
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_settings_load_from_env_example() -> None:
    s = Settings(_env_file=ENV_EXAMPLE)  # type: ignore[call-arg]
    assert s.provider == "ollama"
    assert s.ollama_base_url == "http://localhost:11434/v1"
    assert s.large_model == "llama3.2:3b"
    assert s.max_output_tokens == 256
    assert s.max_spend_usd == 0
    assert s.request_timeout_s == 60
    assert s.model_loading_retry_delay_s == 3
    assert s.healthz_timeout_s == 2
    assert s.price_profile == "claude-list-2026-12"
    assert s.prices_file == Path("config/prices.yaml")
    assert s.usage_write_timeout_s == 2


def test_new_timeouts_have_defaults_when_unset(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "\n".join(
            line
            for line in ENV_EXAMPLE.read_text().splitlines()
            if not line.startswith(
                ("REQUEST_TIMEOUT_S", "MODEL_LOADING", "HEALTHZ_TIMEOUT_S")
            )
        )
    )
    s = Settings(_env_file=env)  # type: ignore[call-arg]
    assert (
        s.request_timeout_s,
        s.model_loading_retry_delay_s,
        s.healthz_timeout_s,
    ) == (60, 3, 2)


def test_max_spend_usd_rejects_negative_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAX_SPEND_USD", "-1")
    with pytest.raises(ValidationError):
        Settings(_env_file=ENV_EXAMPLE)  # type: ignore[call-arg]


# --- cost-accounting ------------------------------------------------------------------------


@pytest.fixture
def gateway_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[pytest.MonkeyPatch]:
    """A complete environment for `create_app()` with no .env in the working directory."""
    monkeypatch.chdir(tmp_path)
    env = {
        "DATABASE_URL": "postgresql+psycopg://u:p@localhost:5432/x",
        "REDIS_URL": "redis://localhost:6379/0",
        "OLLAMA_BASE_URL": "http://ollama.test/v1",
        "LARGE_MODEL": "llama3.2:3b",
        "PRICE_PROFILE": "claude-list-2026-12",
        "PRICES_FILE": str(PRICES_FILE),
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


@pytest.mark.parametrize("bad", ["0", "5.5"])
def test_write_timeout_outside_the_allowed_range_is_rejected(
    gateway_env: pytest.MonkeyPatch, bad: str
) -> None:
    gateway_env.setenv("USAGE_WRITE_TIMEOUT_S", bad)

    with pytest.raises(ValidationError) as info:
        create_app()

    message = str(info.value)
    assert "USAGE_WRITE_TIMEOUT_S" in message
    assert "greater than 0 and at most 5 seconds" in message

    get_settings.cache_clear()
    gateway_env.setenv("USAGE_WRITE_TIMEOUT_S", "5")
    assert create_app().title == "TokenSaver gateway"


# --- add-prompt-caching ------------------------------------------------------------------


def test_unknown_prompt_cache_ttl_is_rejected(gateway_env: pytest.MonkeyPatch) -> None:
    gateway_env.setenv("PROMPT_CACHE_TTL", "10m")

    with pytest.raises(ValidationError) as info:
        create_app()

    message = str(info.value)
    assert "PROMPT_CACHE_TTL" in message
    assert "'5m' or '1h'" in message


def test_unknown_prompt_cache_scope_is_rejected(
    gateway_env: pytest.MonkeyPatch,
) -> None:
    gateway_env.setenv("PROMPT_CACHE_SCOPE", "org")

    with pytest.raises(ValidationError) as info:
        create_app()

    message = str(info.value)
    assert "PROMPT_CACHE_SCOPE" in message
    assert "'workspace' or 'tenant'" in message


def test_prompt_cache_settings_have_defaults(gateway_env: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.prompt_cache_ttl == "5m"
    assert settings.prompt_cache_scope == "workspace"
    assert settings.prompt_cache_timeout_s == 0.5


def test_prompt_cache_timeout_must_be_positive(gateway_env: pytest.MonkeyPatch) -> None:
    gateway_env.setenv("PROMPT_CACHE_TIMEOUT_S", "0")

    with pytest.raises(ValidationError, match="prompt_cache_timeout_s"):
        create_app()


def test_invalid_keep_alive_is_rejected_at_startup(
    gateway_env: pytest.MonkeyPatch,
) -> None:
    gateway_env.setenv("OLLAMA_KEEP_ALIVE", "soon")

    with pytest.raises(ValidationError) as info:
        create_app()

    assert "OLLAMA_KEEP_ALIVE" in str(info.value)

    get_settings.cache_clear()
    gateway_env.setenv("OLLAMA_KEEP_ALIVE", "1h30m")
    assert create_app().title == "TokenSaver gateway"


# --- add-live-data-bypass ----------------------------------------------------------------


@pytest.mark.parametrize("bad", ["1.5", "-0.1", "nan"])
def test_a_threshold_outside_0_to_1_is_refused(
    gateway_env: pytest.MonkeyPatch, bad: str
) -> None:
    gateway_env.setenv("LIVE_DATA_THRESHOLD", bad)

    with pytest.raises(ValidationError) as info:
        create_app()

    assert "LIVE_DATA_THRESHOLD" in str(info.value)


def test_live_data_settings_have_defaults(gateway_env: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.embedding_model is None
    assert settings.gateway_embedding_device == "cpu"
    assert settings.live_data_model == Path("models/live_data/classifier.json")
    assert settings.live_data_threshold is None
    assert settings.live_data_timeout_s == 0.5

    gateway_env.setenv("LIVE_DATA_THRESHOLD", "0.25")
    assert Settings(_env_file=None).live_data_threshold == 0.25  # type: ignore[call-arg]


def test_the_live_data_timeout_must_be_positive(
    gateway_env: pytest.MonkeyPatch,
) -> None:
    gateway_env.setenv("LIVE_DATA_TIMEOUT_S", "0")

    with pytest.raises(ValidationError, match="live_data_timeout_s"):
        create_app()
