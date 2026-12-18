"""`tokensaver` command line: tenant key management."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from typing import TextIO

from tokensaver.db import make_engine, make_sessionmaker
from tokensaver.settings import Settings, get_settings
from tokensaver.tenants import (
    PostgresTenantStore,
    TenantExistsError,
    TenantNotFoundError,
    TenantRevokedError,
    TenantStore,
)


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
    return parser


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


async def _run(args: argparse.Namespace, settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    try:
        store = PostgresTenantStore(make_sessionmaker(engine))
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


def run(argv: Sequence[str], settings: Settings) -> int:
    args = build_parser().parse_args(argv)
    return asyncio.run(_run(args, settings))


def main() -> None:
    sys.exit(run(sys.argv[1:], get_settings()))
