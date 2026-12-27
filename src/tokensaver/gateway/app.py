"""The gateway app factory. `make run` starts it with `uvicorn --factory`.

There is no module-level app, so importing this module needs no .env or environment.
"""

import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime

import anyio
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from tokensaver.accounting.prices import PriceTable
from tokensaver.accounting.store import PostgresUsageStore, UsageStore
from tokensaver.accounts import AccountService, MockAccountService
from tokensaver.accounts.selection import load_record_keywords
from tokensaver.cache import CacheGate, ResponseCache
from tokensaver.classifier.live_data import (
    Classifier,
    LiveDataMetrics,
    build_classifier,
    warm_up,
)
from tokensaver.db import make_engine, make_sessionmaker
from tokensaver.embeddings import SharedEncoder, load_encoder
from tokensaver.gateway import proxy
from tokensaver.gateway import usage as usage_report
from tokensaver.gateway.errors import register_error_handlers
from tokensaver.gateway.health import (
    HealthCheck,
    ollama_check,
    postgres_check,
    redis_check,
    run_checks,
)
from tokensaver.gateway.request_context import RequestContextMiddleware
from tokensaver.gateway.services import Services, get_services, utc_now
from tokensaver.identity.secrets import SecretCipher
from tokensaver.prompting import (
    PromptCacheMetrics,
    PromptCacheProjector,
    PromptCacheStore,
    RedisPromptCacheStore,
)
from tokensaver.providers import Provider, build_provider
from tokensaver.settings import Settings, get_settings
from tokensaver.tenants import PostgresTenantStore, TenantStore

log = logging.getLogger(__name__)


async def start_encoder(
    settings: Settings, encoder: SharedEncoder | None
) -> tuple[SharedEncoder | None, str | None]:
    """The process's one shared encoder (or the given one) and, if it failed, why.

    Loading takes a few seconds, so it runs in a worker thread. A failure leaves the gateway
    running with no encoder: the live-data classifier then treats every request as live.
    """
    if encoder is not None or settings.embedding_model is None:
        return encoder, None
    model, device = settings.embedding_model, settings.gateway_embedding_device
    try:
        return await anyio.to_thread.run_sync(load_encoder, model, device), None
    except Exception as exc:  # noqa: BLE001 - the gateway still starts, failing safe
        log.warning("embedding model %s did not load: %s", model, exc)
        return None, f"{type(exc).__name__}: {exc}"


def create_app(
    settings: Settings | None = None,
    provider: Provider | None = None,
    tenant_store: TenantStore | None = None,
    health_checks: Mapping[str, HealthCheck] | None = None,
    usage_store: UsageStore | None = None,
    clock: Callable[[], datetime] | None = None,
    prompt_cache_store: PromptCacheStore | None = None,
    encoder: SharedEncoder | None = None,
    live_data: Classifier | None = None,
    response_cache: ResponseCache | None = None,
    account_service: AccountService | None = None,
) -> FastAPI:
    """Build the gateway. Anything not passed in is created when the app starts.

    Nothing connects at import or construction time: engines and clients connect lazily.
    Invalid settings, or a LARGE_MODEL the price profile cannot price, fail right here, so
    `uvicorn --factory` refuses to start. A paid provider with MAX_SPEND_USD=0 fails at
    startup. Without `settings`, they are read from the environment and `.env` now, when
    the factory runs, not at import.

    The embedding encoder (from EMBEDDING_MODEL, on GATEWAY_EMBEDDING_DEVICE) and the live-data
    classifier are built in the lifespan unless passed in, and the classifier is warmed up through
    the request path; none of this ever stops the gateway from starting (it fails safe).
    The response cache defaults to `NullResponseCache`; it always sits behind a `CacheGate`.
    The account service defaults to the seeded `MockAccountService`; the record-keywords file is
    read here, so a bad one stops the gateway (add-live-account-context).
    """
    settings = settings if settings is not None else get_settings()
    prices = PriceTable.load(settings.prices_file, settings.price_profile)
    prices.price_for(settings.large_model)  # no projected cost, no gateway
    # Settings already refused signing without its two secrets; the CLI may set the key alone.
    key = settings.encryption_key()
    signing_cipher = SecretCipher(key) if key is not None else None
    salt = settings.customer_id_hash_salt
    hash_salt = salt.get_secret_value().encode() if salt is not None else None
    record_keywords = load_record_keywords(settings.live_account_records_file)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            active_provider = provider
            if active_provider is None:
                active_provider = build_provider(settings)
                stack.push_async_callback(active_provider.aclose)

            tenants = tenant_store
            checks = health_checks
            usage = usage_store
            cache_store = prompt_cache_store
            redis: Redis | None = None
            if checks is None or cache_store is None:
                # One client for the health check and the prompt cache; it connects lazily.
                redis = Redis.from_url(settings.redis_url)
                stack.push_async_callback(redis.aclose)
            if cache_store is None:
                assert redis is not None
                cache_store = RedisPromptCacheStore(redis)
            if tenants is None or checks is None or usage is None:
                engine = make_engine(settings.database_url)
                stack.push_async_callback(engine.dispose)
                sessions = make_sessionmaker(engine)
                if tenants is None:
                    tenants = PostgresTenantStore(sessions)
                if usage is None:
                    usage = PostgresUsageStore(sessions)
                if checks is None:
                    assert redis is not None
                    http = await stack.enter_async_context(httpx.AsyncClient())
                    checks = {
                        "redis": redis_check(redis),
                        "postgres": postgres_check(engine),
                        "ollama": ollama_check(
                            http, settings.ollama_base_url, settings.large_model
                        ),
                    }

            now = clock or utc_now
            cache_metrics = PromptCacheMetrics()
            live_metrics = LiveDataMetrics()
            shared_encoder, encoder_error = await start_encoder(settings, encoder)
            classifier = live_data or build_classifier(
                settings, shared_encoder, encoder_error, live_metrics
            )
            await warm_up(classifier)
            app.state.services = Services(
                settings=settings,
                provider=active_provider,
                tenants=tenants,
                health_checks=checks,
                prices=prices,
                usage=usage,
                prompt_cache=PromptCacheProjector(
                    cache_store,
                    prices,
                    cache_metrics,
                    now,
                    ttl=settings.prompt_cache_ttl,
                    scope=settings.prompt_cache_scope,
                    timeout_s=settings.prompt_cache_timeout_s,
                ),
                prompt_cache_metrics=cache_metrics,
                live_data=classifier,
                response_cache=CacheGate(response_cache),
                accounts=account_service
                or MockAccountService(
                    settings.account_service_seed,
                    customers=settings.account_service_customers,
                ),
                record_keywords=record_keywords,
                encoder=shared_encoder,
                live_data_metrics=live_metrics,
                clock=now,
                signing_cipher=signing_cipher,
                customer_hash_salt=hash_salt,
            )
            yield

    app = FastAPI(title="TokenSaver gateway", lifespan=lifespan)
    register_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(proxy.router)
    app.include_router(usage_report.router)

    @app.get("/healthz")
    async def healthz(request: Request) -> JSONResponse:
        services = get_services(request)
        results = await run_checks(
            services.health_checks, services.settings.healthz_timeout_s
        )
        healthy = all(result == "ok" for result in results.values())
        return JSONResponse(
            {"status": "ok" if healthy else "degraded", "checks": results},
            status_code=200 if healthy else 503,
        )

    return app
