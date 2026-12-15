"""The objects a running gateway shares between requests."""

from collections.abc import Mapping
from dataclasses import dataclass

from fastapi import Request

from tokensaver.gateway.health import HealthCheck
from tokensaver.providers import Provider
from tokensaver.settings import Settings
from tokensaver.tenants import TenantStore


@dataclass
class Services:
    settings: Settings
    provider: Provider
    tenants: TenantStore
    health_checks: Mapping[str, HealthCheck]


def get_services(request: Request) -> Services:
    services = request.app.state.services
    assert isinstance(services, Services), "app lifespan has not run"
    return services
