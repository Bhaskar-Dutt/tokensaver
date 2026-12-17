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
