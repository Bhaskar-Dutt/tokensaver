"""Who the customer is: only from the tenant-signed headers (add-live-account-context).

`verify_customer` runs first in a chat completion, right after tenant authentication and before
the live-data decision, so a bad signature costs no scoring. A rejection is recorded (route
`fixed`, status `refused`, zero cost) and answered 401 `invalid_customer_signature`, with no
account lookup and no provider call, whether the request is live or static.
"""

import logging
from dataclasses import replace

from fastapi import Request

from tokensaver.accounting.recorder import UsageRecord
from tokensaver.gateway.errors import invalid_customer_signature
from tokensaver.gateway.services import Services
from tokensaver.identity.headers import (
    CustomerIdentity,
    SignatureRejected,
    customer_hash,
    present,
    read_headers,
    verify,
)
from tokensaver.identity.secrets import SecretDecryptError
from tokensaver.tenants import Tenant

log = logging.getLogger("tokensaver.identity")

INVALID_CUSTOMER_SIGNATURE = "invalid_customer_signature"


async def verify_customer(
    services: Services, request: Request, tenant: Tenant, base: UsageRecord
) -> CustomerIdentity | None:
    """The verified customer, None without customer headers, or 401 (recorded at zero cost)."""
    try:
        return await _identity(services, request, tenant)
    except SignatureRejected as exc:
        await services.record(
            replace(
                base,
                route="fixed",
                status="refused",
                error_type=INVALID_CUSTOMER_SIGNATURE,
            )
        )
        # `from None`: the message names the failed check; nothing else is chained or echoed.
        raise invalid_customer_signature(str(exc)) from None


async def _identity(
    services: Services, request: Request, tenant: Tenant
) -> CustomerIdentity | None:
    if not present(request.headers):
        return None
    if not services.settings.customer_signing_enabled:
        raise SignatureRejected("Customer signing is not enabled on this gateway.")
    headers = read_headers(request.headers)
    assert headers is not None
    stored = await services.tenants.signing_secret_ciphertext(tenant.id)
    if stored is None:
        raise SignatureRejected("This tenant has no customer signing secret.")
    cipher, salt = services.signing_cipher, services.customer_hash_salt
    assert cipher is not None and salt is not None, "settings require both when enabled"
    try:
        secret = cipher.decrypt(tenant.id, stored)
    except SecretDecryptError:
        log.error(
            "the signing secret of tenant_id=%s does not decrypt with the configured "
            "CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY",
            tenant.id,
        )
        raise SignatureRejected(
            "This tenant's signing secret cannot be read; ask the gateway operator."
        ) from None
    verify(secret, headers, services.clock())
    return CustomerIdentity(
        customer_id=headers.customer_id,
        customer_hash=customer_hash(salt, tenant.id, headers.customer_id),
    )
