from pathlib import Path

import pytest
from pydantic import ValidationError

from tokensaver.settings import Settings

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
