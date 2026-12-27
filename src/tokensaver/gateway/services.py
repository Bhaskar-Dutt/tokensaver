"""The objects a running gateway shares between requests."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from fastapi import Request

from tokensaver.accounting.prices import PriceTable
from tokensaver.accounting.recorder import UsageMetrics, UsageRecord, record_usage
from tokensaver.accounting.store import UsageStore
from tokensaver.accounts.context import AccountMetrics
from tokensaver.accounts.models import AccountService
from tokensaver.accounts.selection import RecordKeywords
from tokensaver.cache import CacheGate
from tokensaver.classifier.live_data import (
    Classifier,
    LiveDataMetrics,
    LiveDecision,
    fail_safe_decision,
)
from tokensaver.embeddings import SharedEncoder
from tokensaver.gateway.health import HealthCheck
from tokensaver.identity.secrets import SecretCipher
from tokensaver.prompting import PromptCacheMetrics, PromptCacheProjector
from tokensaver.providers import ChatCompletionRequest, Provider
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
    live_data: Classifier
    response_cache: CacheGate
    # Live account context (add-live-account-context): the account system and which records a
    # question needs.
    accounts: AccountService
    record_keywords: RecordKeywords
    # The one embedding encoder of this process (CLAUDE.md); None without EMBEDDING_MODEL.
    encoder: SharedEncoder | None = None
    live_data_metrics: LiveDataMetrics = field(default_factory=LiveDataMetrics)
    metrics: UsageMetrics = field(default_factory=UsageMetrics)
    prompt_cache_metrics: PromptCacheMetrics = field(default_factory=PromptCacheMetrics)
    account_metrics: AccountMetrics = field(default_factory=AccountMetrics)
    clock: Callable[[], datetime] = utc_now
    # Signed customer identity (add-live-account-context); both None while signing is disabled.
    signing_cipher: SecretCipher | None = None
    customer_hash_salt: bytes | None = None

    async def decide(self, request: ChatCompletionRequest) -> LiveDecision:
        """The live-data decision. Never raises: a failing classifier means live."""
        try:
            return await self.live_data.decide(request)
        except Exception:  # noqa: BLE001 - an undecidable request is live (fail safe)
            return fail_safe_decision(self.live_data_metrics, "error")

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
