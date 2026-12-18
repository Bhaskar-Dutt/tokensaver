# Proposal: add-tenant-key-rotation

## Why

A tenant's API key can be revoked today, but it cannot be replaced: a leaked key, or a key that was printed once
and then lost, leaves the tenant locked out unless it is deleted by hand in PostgreSQL and created again. A rotate
command gives the tenant a new key in one step, keeps its id (so its request log and usage report stay attached),
and makes the old key stop working at once.

## What Changes

- New command `tokensaver tenants rotate <name>`:
  - it generates a new key, the same way `create` does (`ts_` plus 32 bytes of URL-safe randomness);
  - it stores only the new key's SHA-256 digest, replacing the old digest on the tenant's row;
  - it prints the new key exactly once, to standard output, and nowhere else;
  - any previous key stops authenticating from the next request on;
  - an active tenant rotates without any flag. A revoked tenant rotates only with `--reactivate`, which also makes
    it active again. Without the flag, rotating a revoked tenant fails with exit status 1 and an error naming the
    flag, and changes nothing. A revoked tenant may have been revoked on purpose, so bringing it back must be
    explicit.
- Rotating a tenant that does not exist fails with exit status 1 and `error: no such tenant: <name>` on standard
  error, and changes nothing.
- Each tenant row records when its current key was issued, in a new UTC column `key_rotated_at`: `create` sets it
  to the creation time and `rotate` to the rotation time; `revoke` leaves it alone. Existing tenants get their
  `created_at`, which is when their only key was issued. There is no `list` or `show` command, so no output shows
  it yet; it is read with SQL.
- `TenantStore` gains `rotate(name, *, reactivate=False)`, which returns the tenant, the new key and whether the
  tenant had been revoked. It is implemented by `PostgresTenantStore` and by the in-memory store in the tests.
- `create` and `revoke` keep their commands, output and behavior. The only difference is that the row `create`
  inserts also gets `key_rotated_at`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `tenant-auth`: adds the requirements "Key rotation" and "Key issue time". The existing requirements, including
  "Key management command" for `create` and `revoke`, stay as they are.

## Impact

- Code: `src/tokensaver/tenants/store.py` (`TenantStore.rotate`, `PostgresTenantStore.rotate`, a new
  `TenantRevokedError`), `src/tokensaver/tenants/models.py` (`key_rotated_at`) and `src/tokensaver/cli.py` (the
  `rotate` subcommand and its `--reactivate` flag). The gateway is unchanged: it already looks each key up by
  its digest on every request, with no cache, so a replaced digest is rejected on the next request.
- Tests: `tests/fakes.py` (`InMemoryTenantStore.rotate`), `tests/test_tenants.py` (PostgreSQL and CLI) and a
  gateway test for the 401.
- Database: migration `0004_tenant_key_rotated_at` adds `tenants.key_rotated_at TIMESTAMPTZ NOT NULL DEFAULT
  now()`, filled from `created_at` for existing rows. A tenant still has one key, held in `tenants.key_hash`;
  rotation updates that column and `key_rotated_at`, and with `--reactivate` clears `revoked_at`, on the same row.
- Docs: README's tenant commands gain `rotate`. CLAUDE.md and `.env.example` need no change: the tenants CLI is not
  a `make` target, and there is no new setting.
- New env vars: none. New dependencies: none. New folders: none.
- Dependencies on earlier changes: `add-proxy-baseline` (archived), which created the `tenants` table, the
  `TenantStore` protocol, key hashing and the tenants CLI. It does not depend on the planned changes still to come.
- Cost: none; no provider is called.

## Out of scope

- More than one active key per tenant, or a grace period in which the old and new keys both work. The old key
  stops working at once, as the request asks.
- A `tenants list` or `tenants show` command. `key_rotated_at` is stored and readable with SQL; showing it in a
  command would come with such a command, in a later change.
- A history of past keys or rotations. Only the current key's issue time is kept.
- Rotating keys through the HTTP API, or letting a tenant rotate its own key. The CLI stays the only way to manage
  keys.
- Deleting tenants.
- Requests already in progress when the key is rotated: they were authenticated before the rotation and finish
  normally. Only new requests are checked against the new digest.
