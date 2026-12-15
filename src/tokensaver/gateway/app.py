"""The gateway app. `make run` serves `tokensaver.gateway.app:app`."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from tokensaver.db import make_engine, make_sessionmaker
from tokensaver.gateway import proxy
from tokensaver.gateway.errors import register_error_handlers
from tokensaver.gateway.health import (
    HealthCheck,
    ollama_check,
    postgres_check,
    redis_check,
    run_checks,
)
from tokensaver.gateway.services import Services, get_services
from tokensaver.providers import Provider, build_provider
from tokensaver.settings import Settings, get_settings
from tokensaver.tenants import PostgresTenantStore, TenantStore


def create_app(
    settings: Settings,
    provider: Provider | None = None,
    tenant_store: TenantStore | None = None,
    health_checks: dict[str, HealthCheck] | None = None,
) -> FastAPI:
    """Build the gateway. Anything not passed in is created when the app starts.

    Nothing connects at import or construction time: engines and clients connect lazily.
    A paid provider with MAX_SPEND_USD=0 makes startup fail.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            active_provider = provider
            if active_provider is None:
                active_provider = build_provider(settings)
                stack.push_async_callback(active_provider.aclose)

            tenants = tenant_store
            checks = health_checks
            if tenants is None or checks is None:
                engine = make_engine(settings.database_url)
                stack.push_async_callback(engine.dispose)
                if tenants is None:
                    tenants = PostgresTenantStore(make_sessionmaker(engine))
                if checks is None:
                    redis = Redis.from_url(settings.redis_url)
                    stack.push_async_callback(redis.aclose)
                    http = await stack.enter_async_context(httpx.AsyncClient())
                    checks = {
                        "redis": redis_check(redis),
                        "postgres": postgres_check(engine),
                        "ollama": ollama_check(
                            http, settings.ollama_base_url, settings.large_model
                        ),
                    }

            app.state.services = Services(
                settings=settings,
                provider=active_provider,
                tenants=tenants,
                health_checks=checks,
            )
            yield

    app = FastAPI(title="TokenSaver gateway", lifespan=lifespan)
    register_error_handlers(app)
    app.include_router(proxy.router)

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


app = create_app(get_settings())
