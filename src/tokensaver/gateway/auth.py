"""Bearer API-key authentication."""

from fastapi import Request

from tokensaver.gateway.errors import invalid_api_key
from tokensaver.gateway.services import get_services
from tokensaver.tenants import Tenant, hash_key


async def require_tenant(request: Request) -> Tenant:
    """FastAPI dependency: the tenant that owns the bearer key, or 401.

    The tenant is also stored on `request.state.tenant` for later middleware (accounting).
    """
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise invalid_api_key(
            "Missing API key. Send it as 'Authorization: Bearer <key>'."
        )
    tenant = await get_services(request).tenants.get_active(hash_key(token))
    if tenant is None:
        # Never echo the key back, not even partly.
        raise invalid_api_key("Incorrect or revoked API key provided.")
    request.state.tenant = tenant
    return tenant
