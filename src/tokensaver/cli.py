"""`tokensaver` command line: tenant keys and signing secrets, and the knowledge-bundle review."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import TextIO

from tokensaver.db import make_engine, make_sessionmaker
from tokensaver.identity.secrets import (
    SecretCipher,
    encode_secret,
    fingerprint,
    generate_secret,
)
from tokensaver.okf.verify import IST, VerifyError, unverify_concept, verify_concept
from tokensaver.settings import Settings, get_settings
from tokensaver.tenants import (
    PostgresTenantStore,
    SigningSecretExistsError,
    SigningSecretMissingError,
    TenantExistsError,
    TenantNotFoundError,
    TenantRevokedError,
    TenantStore,
)

SIGNING_ACTIONS = ("create-signing-secret", "rotate-signing-secret")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tokensaver")
    groups = parser.add_subparsers(dest="group", required=True)

    tenants = groups.add_parser("tenants", help="manage tenant API keys")
    actions = tenants.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", help="create a tenant and print its key once")
    create.add_argument("name")
    revoke = actions.add_parser("revoke", help="revoke a tenant's key")
    revoke.add_argument("name")
    rotate = actions.add_parser(
        "rotate",
        help="give a tenant a new key, print it once, and stop its previous key",
    )
    rotate.add_argument("name")
    rotate.add_argument(
        "--reactivate",
        action="store_true",
        help="required for a revoked tenant: rotate its key and make it active again",
    )
    for action, help_text in (
        (
            "create-signing-secret",
            "give a tenant its customer-signing secret and print it once",
        ),
        (
            "rotate-signing-secret",
            "replace a tenant's customer-signing secret, print it once, and stop the old one",
        ),
    ):
        signing = actions.add_parser(action, help=help_text)
        signing.add_argument("name")

    okf = groups.add_parser("okf", help="review the OKF knowledge bundle (interactive)")
    okf_actions = okf.add_subparsers(dest="action", required=True)
    verify = okf_actions.add_parser(
        "verify",
        help="record that you read a concept and approve it, and lock its body hash",
    )
    verify.add_argument(
        "concept", help="a concept id, such as procedures/cancel-order, or its file"
    )
    verify.add_argument(
        "--by", required=True, help="your name as one word; written as human:<name>"
    )
    unverify = okf_actions.add_parser(
        "unverify",
        help="remove a concept's verified.lock entry (after a rename or delete, or to withdraw it)",
    )
    unverify.add_argument(
        "concept", help="a concept id, such as procedures/cancel-order"
    )
    for command in (verify, unverify):
        command.add_argument(
            "--bundle", type=Path, default=Path("knowledge"), help="default: knowledge"
        )
    return parser


def run_okf(
    args: argparse.Namespace,
    stdin: TextIO,
    out: TextIO,
    err: TextIO,
    now: datetime | None = None,
) -> int:
    """Run `okf verify` or `okf unverify`; only a reviewer at a terminal can confirm them."""
    if not stdin.isatty():
        print(
            f"error: tokensaver okf {args.action} needs an interactive terminal: "
            "the reviewer confirms by typing the concept id. Nothing was changed.",
            file=err,
        )
        return 1

    def confirm(concept_id: str, details: str) -> bool:
        print(details, file=out)
        print(f"Type {concept_id} to confirm: ", end="", file=out, flush=True)
        return stdin.readline().strip() == concept_id

    try:
        if args.action == "verify":
            entry = verify_concept(
                args.bundle, args.concept, args.by, now or datetime.now(IST), confirm
            )
            print(
                f"Verified as {entry.by} at {entry.at}; locked hash {entry.hash}.",
                file=out,
            )
        else:
            entry = unverify_concept(args.bundle, args.concept, confirm)
            print(
                f"Removed the lock entry (hash {entry.hash}, {entry.by} at {entry.at}).",
                file=out,
            )
    except VerifyError as exc:
        print(f"error: {exc}", file=err)
        return 1
    return 0


async def run_tenants(
    action: str,
    name: str,
    store: TenantStore,
    out: TextIO,
    err: TextIO,
    *,
    reactivate: bool = False,
) -> int:
    try:
        if action == "create":
            _, key = await store.create(name)
            print(
                f"Created tenant {name!r}. API key (shown once; store it now):",
                file=out,
            )
            print(key, file=out)
        elif action == "rotate":
            _, key, was_revoked = await store.rotate(name, reactivate=reactivate)
            again = " and made it active again" if was_revoked else ""
            print(
                f"Rotated the key of tenant {name!r}{again}. "
                "The previous key no longer works.",
                file=out,
            )
            print("New API key (shown once; store it now):", file=out)
            print(key, file=out)
        else:
            await store.revoke(name)
            print(f"Revoked the key of tenant {name!r}.", file=out)
    except (TenantExistsError, TenantNotFoundError, TenantRevokedError) as exc:
        print(f"error: {exc}", file=err)
        return 1
    return 0


async def run_signing_secret(
    action: str,
    name: str,
    store: TenantStore,
    cipher: SecretCipher,
    out: TextIO,
    err: TextIO,
) -> int:
    """Create or rotate a tenant's signing secret: stored only encrypted, printed once on `out`."""
    secret = generate_secret()
    digest = fingerprint(secret)

    def seal(tenant_id: int) -> bytes:
        return cipher.encrypt(tenant_id, secret)

    try:
        if action == "create-signing-secret":
            await store.create_signing_secret(name, seal, digest)
            print(f"Created the signing secret of tenant {name!r}.", file=out)
        else:
            await store.rotate_signing_secret(name, seal, digest)
            print(
                f"Rotated the signing secret of tenant {name!r}. "
                "The previous secret no longer verifies.",
                file=out,
            )
    except (
        TenantNotFoundError,
        SigningSecretExistsError,
        SigningSecretMissingError,
    ) as exc:
        print(f"error: {exc}", file=err)
        return 1
    print(
        "Signing secret (shown once; give it to the tenant's backend now). It is URL-safe "
        "base64: decode it to the 32-byte HMAC-SHA256 key.",
        file=out,
    )
    print(encode_secret(secret), file=out)
    print(f"Fingerprint (SHA-256): {digest}", file=out)
    return 0


async def _run(args: argparse.Namespace, settings: Settings) -> int:
    key = settings.encryption_key() if args.action in SIGNING_ACTIONS else None
    if args.action in SIGNING_ACTIONS and key is None:
        print(
            "error: CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY is not set: signing secrets are stored "
            "only encrypted, so set it in .env first (see .env.example). Nothing was stored.",
            file=sys.stderr,
        )
        return 1
    engine = make_engine(settings.database_url)
    try:
        store = PostgresTenantStore(make_sessionmaker(engine))
        if key is not None:
            return await run_signing_secret(
                args.action, args.name, store, SecretCipher(key), sys.stdout, sys.stderr
            )
        return await run_tenants(
            args.action,
            args.name,
            store,
            sys.stdout,
            sys.stderr,
            reactivate=getattr(args, "reactivate", False),
        )
    finally:
        await engine.dispose()


def run(argv: Sequence[str], settings: Settings | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.group == "okf":
        return run_okf(args, sys.stdin, sys.stdout, sys.stderr)
    return asyncio.run(_run(args, settings or get_settings()))


def main() -> None:
    sys.exit(run(sys.argv[1:]))
