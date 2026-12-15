"""Startup scenarios from specs/llm-providers."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.fakes import InMemoryTenantStore, make_settings
from tokensaver.gateway.app import create_app
from tokensaver.gateway.services import Services
from tokensaver.providers import OllamaProvider, PaidProviderDisabled

pytestmark = pytest.mark.usefixtures("no_network")


async def test_ollama_provider_is_selected_by_the_provider_setting() -> None:
    app = create_app(
        make_settings(provider="ollama"),
        tenant_store=InMemoryTenantStore(),
        health_checks={},
    )

    async with app.router.lifespan_context(app):
        services = app.state.services
        assert isinstance(services, Services)
        assert isinstance(services.provider, OllamaProvider)


async def test_paid_provider_refuses_to_start_at_zero_spend() -> None:
    app = create_app(
        make_settings(provider="claude", max_spend_usd=0.0),
        tenant_store=InMemoryTenantStore(),
        health_checks={},
    )

    with pytest.raises(PaidProviderDisabled, match="MAX_SPEND_USD=0"):
        async with app.router.lifespan_context(app):
            pass


async def test_startup_opens_no_connections() -> None:
    # Real engine, Redis and HTTP clients are built, but none connects until used.
    app = create_app(make_settings())

    async with app.router.lifespan_context(app):
        assert isinstance(app.state.services, Services)


def test_importing_the_gateway_needs_no_env(tmp_path: Path) -> None:
    # An empty environment and a working directory without .env: import must still work.
    result = subprocess.run(
        [sys.executable, "-c", "import tokensaver.gateway.app"],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
