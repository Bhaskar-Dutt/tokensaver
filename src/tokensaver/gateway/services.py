"""The objects a running gateway shares between requests."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from fastapi import Request

from tokensaver.accounting.prices import PriceTable
from tokensaver.accounting.recorder import UsageMetrics, UsageRecord, record_usage
from tokensaver.accounting.store import UsageStore
from tokensaver.gateway.health import HealthCheck
from tokensaver.prompting import PromptCacheMetrics, PromptCacheProjector
from tokensaver.providers import Provider
from tokensaver.settings import Settings
from tokensaver.tenants import TenantStore


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Services:
    settings: Settings
    provider: Provider
    tenants: TenantStore
    health_checks: Mapping[str, HealthCheck]
    prices: PriceTable
    usage: UsageStore
    prompt_cache: PromptCacheProjector
    metrics: UsageMetrics = field(default_factory=UsageMetrics)
    prompt_cache_metrics: PromptCacheMetrics = field(default_factory=PromptCacheMetrics)
    clock: Callable[[], datetime] = utc_now

    async def record(self, record: UsageRecord) -> bool:
        """Store one request's usage row. Never raises (see `record_usage`)."""
        return await record_usage(
            self.usage,
            self.prices,
            self.metrics,
            record,
            self.settings.usage_write_timeout_s,
            ttl=self.settings.prompt_cache_ttl,
        )


def get_services(request: Request) -> Services:
    services = request.app.state.services
    assert isinstance(services, Services), "app lifespan has not run"
    return services
