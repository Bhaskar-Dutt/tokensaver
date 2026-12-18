# Design: add-tenant-key-rotation

## Context

See proposal.md, Why. The current state that shapes the approach:

- A tenant is one row of `tenants`: `id`, unique `name`, unique `key_hash` (SHA-256 hex of its key),
  `created_at` and `revoked_at`. A tenant has exactly one key. `request_log.tenant_id` references `tenants.id`.
- `require_tenant` hashes the bearer key and calls `TenantStore.get_active(key_hash)` on every request, which
  matches `key_hash` with `revoked_at IS NULL`. There is no cache of tenants or keys in the gateway or in Redis.
- `tokensaver tenants create|revoke` lives in `src/tokensaver/cli.py`. It runs `run_tenants(action, name, store,
  out, err)` and returns exit status 0 or 1. `create` prints the key once on standard output, and errors go to
  standard error as `error: <message>`. There is no `list` or `show` command.
- Nothing in the tenants code logs. The gateway's auth never echoes a key back.
- The test database is created and migrated to head once per test session (`tests/conftest.py`), so a new
  migration is exercised by every `db` test.
- No model, index or dataset is loaded: this change has no memory or latency cost on the 8 GB Mac and never calls
  Ollama.

## Goals / Non-Goals

**Goals:**
- Swap a tenant's key digest in one atomic database statement, so the old key fails on the very next request.
- Keep the tenant's id, so its request log rows and usage report stay attached.
- Bring a revoked tenant back only when the operator says so explicitly.
- Record when each tenant's current key was issued.
- Prove with a test that the new key reaches standard output once and no log at all, including the database
  driver's statement log.

**Non-Goals:**
- Any change to `revoke`, to `create`'s output or to the gateway.
- Showing `key_rotated_at` in a command (there is none to show it in; proposal, Out of scope).

## Decisions

### 1. One `UPDATE … RETURNING` decides and applies the rotation

`PostgresTenantStore.rotate(name, *, reactivate=False) -> tuple[Tenant, str, bool]` generates the key with
`generate_key()` and runs one statement:

```sql
WITH old AS (SELECT id, revoked_at FROM tenants WHERE name = :name FOR UPDATE)
UPDATE tenants
SET key_hash = :new_digest, key_rotated_at = now(), revoked_at = NULL
FROM old
WHERE tenants.id = old.id AND (old.revoked_at IS NULL OR :reactivate)
RETURNING tenants.id, tenants.name, old.revoked_at IS NOT NULL AS was_revoked
```

- **A row returned:** commit, and return `(Tenant(id, name), key, was_revoked)`. Clearing `revoked_at` changes
  nothing for an active tenant, so one statement serves both cases.
- **Why the CTE:** `RETURNING` sees the row after the `SET`, and `RETURNING old.…` needs PostgreSQL 18; the dev
  stack runs 16.16. Columns of the joined `old` CTE keep their values from before the update, so `was_revoked` is
  the state the decision was made on. `FOR UPDATE` locks the row from the read to the write. This form was run
  on PostgreSQL 16.16 against a temporary table, in a transaction that was rolled back: a revoked tenant with the
  flag reported `was_revoked` true and was reactivated, the same without the flag matched no row and changed
  nothing, and an active tenant reported false.
- **No row returned:** nothing was changed. The store then reads `SELECT revoked_at FROM tenants WHERE name =
  :name` only to choose the error:
  - no row: `TenantNotFoundError("no such tenant: <name>")`, the same error `revoke` raises;
  - a row: `TenantRevokedError("tenant <name> is revoked; pass --reactivate to rotate its key and make it active
    again")`, a new error next to `TenantNotFoundError`.

  The `UPDATE` alone decides whether anything changes. The `SELECT` only words the error, so a concurrent
  `revoke` or `create` between the two cannot make a refused rotation change anything.
- `TenantStore` (the protocol) gains `rotate`. `InMemoryTenantStore` in `tests/fakes.py` follows the same rules and
  raises the same errors.

Alternatives considered:
- `SELECT` the tenant, then `UPDATE` it: two round trips and a window in which a concurrent `revoke` interleaves
  with the decision. Here the decision is the `UPDATE`'s own `WHERE`.
- Insert a new tenant row and revoke the old one: it gives the tenant a new id, which detaches its request log and
  usage report, and the unique `name` forbids it anyway.
- A second key column, so both keys work for a while: that is a grace period, which is out of scope (proposal).

### 2. The old key stops because its digest no longer exists

Nothing needs invalidating: `get_active` reads PostgreSQL on every request, and after the `UPDATE` no row holds
the old digest. A request already authenticated before the rotation finishes normally (proposal, Out of scope).

### 3. A revoked tenant needs `--reactivate`

- A tenant may be revoked on purpose, for example a customer who left. Rotation must not bring it back by
  accident, so a revoked tenant rotates only with `--reactivate`, which also clears `revoked_at`.
- Without the flag, rotation of a revoked tenant is refused and changes nothing: not the digest, not
  `revoked_at`, not `key_rotated_at` (decision 1).
- An active tenant rotates with or without the flag; for it, `--reactivate` has nothing to do.
- `revoke` after `rotate` works as before.

Alternatives considered:
- Rotation always reactivates (the first draft of this design): one command fewer to remember, but an operator
  rotating "every key" in a script would silently bring back revoked tenants.
- A separate `tenants reactivate` command: it would have to issue a new key anyway, because the revoked key may
  be the leaked one. That is rotation with another name.

### 4. CLI wording and exit status

- `build_parser` gains `rotate` with one `name` argument and a `--reactivate` flag (`store_true`). `run_tenants`
  gains the `rotate` branch and catches `TenantRevokedError` with the existing `TenantNotFoundError` handling.
- Success, exit status 0, standard output:

  ```text
  Rotated the key of tenant 'acme'. The previous key no longer works.
  New API key (shown once; store it now):
  ts_…
  ```

  With `--reactivate` on a revoked tenant, the first line is `Rotated the key of tenant 'acme' and made it active
  again. The previous key no longer works.` As with `create`, the key is the last line, so scripts and tests can
  take it with `splitlines()[-1]`.
- Refused, exit status 1, nothing on standard output:
  - unknown tenant: `error: no such tenant: nobody` on standard error;
  - revoked tenant without the flag: `error: tenant acme is revoked; pass --reactivate to rotate its key and make
    it active again` on standard error.

  The first line is chosen from the `was_revoked` that `rotate` returns (decision 1).

### 5. `key_rotated_at`: when the current key was issued

- **Column:** `tenants.key_rotated_at TIMESTAMPTZ NOT NULL DEFAULT now()`. `TIMESTAMPTZ` stores an instant, which
  PostgreSQL keeps in UTC; the driver returns a timezone-aware `datetime`. The name is the one the request gave;
  for a tenant that was never rotated it holds the creation time, which is when its key was issued.
- **Set by:**
  - `create`: the column default. `created_at` also defaults to `now()`, and `now()` is fixed for a transaction,
    so the two are equal;
  - `rotate`: `key_rotated_at = now()` in decision 1's `UPDATE`;
  - nothing else: `revoke` and a refused rotation leave it alone.
- **Migration `0004_tenant_key_rotated_at`:**
  1. add the column as nullable;
  2. `UPDATE tenants SET key_rotated_at = created_at`, because every existing key was issued when its tenant was
     created (there was no rotation before this change);
  3. set it `NOT NULL` with the server default `now()`.

  Downgrade drops the column. `TenantRow` gains the mapped column. `Tenant`, the dataclass the gateway uses, is
  unchanged: nothing in a request needs the time.
- **Shown nowhere yet.** There is no `list` or `show` command, and adding one is out of scope. The value is read
  with SQL.

Alternatives considered:
- A nullable column left NULL for tenants never rotated: "when was this key issued" would then need
  `coalesce(key_rotated_at, created_at)` everywhere it is read.
- A separate `tenant_key_events` table: a history, which is out of scope (proposal).

### 6. Where the key travels, and how the log test proves it

- The plain key exists only in `rotate`'s return value and the CLI's `print`. Only its digest is sent to
  PostgreSQL, so even a statement log with parameters shows the digest, never the key.
- **Test** (`test_the_rotated_key_is_never_written_to_logs`, PostgreSQL):
  - `caplog` at DEBUG for the root logger and for `sqlalchemy.engine`, which makes SQLAlchemy log every statement
    and its parameters (as `echo=True` would);
  - run `cli.run(["tenants", "rotate", "acme"], settings)`;
  - assert that no captured record's formatted message contains the new key, that standard output contains it
    exactly once, and that standard error does not contain it;
  - assert as a control that some captured record contains the new key's digest. That proves the statement log
    really ran, so the test cannot pass just because nothing was logged.

### 7. Tests by scenario

| Scenario | Test | Store |
|---|---|---|
| Rotating after revoke gives a working key | `test_rotating_after_revoke_gives_a_working_key` | PostgreSQL, through the CLI |
| Rotate of a revoked tenant without --reactivate is refused | `test_rotate_of_a_revoked_tenant_without_reactivate_is_refused` | PostgreSQL, through the CLI |
| The old key is rejected after rotate | `test_the_old_key_is_rejected_after_rotate` | in-process gateway, in-memory store |
| Rotating an unknown tenant changes nothing | `test_rotating_an_unknown_tenant_changes_nothing` | PostgreSQL, through the CLI |
| The rotated key is never written to logs | `test_the_rotated_key_is_never_written_to_logs` | PostgreSQL, through the CLI |
| Creating and rotating a key records when it was issued | `test_creating_and_rotating_a_key_records_when_it_was_issued` | PostgreSQL, through the store |

The PostgreSQL tests are `db`-marked and use the existing helpers in `tests/test_tenants.py`. "Unchanged" is checked
by comparing the whole `tenants` row (every column) before and after. The gateway test uses `running_gateway`, whose
tenant `acme` lives in an `InMemoryTenantStore`, and asserts that the fake provider received no call for the 401.
The issue-time test brackets the rotation with `datetime.now(UTC)` read before and after it.

## Risks / Trade-offs

- [A later change caches tenant lookups (for example in Redis for `add-tenant-budgets` or `add-reliability`)] → A
  cached digest would keep the old key working after `rotate` or `revoke`. Such a change must invalidate the cache
  on both; the old-key scenario's test would catch a cache that does not.
- [Two concurrent rotations of the same tenant] → Both run, the last `UPDATE` wins, and only the key printed by
  the later command works. Rotation is an operator action, so this is acceptable and needs no lock.
- [The new digest collides with another tenant's] → The unique index on `key_hash` would raise, and the
  transaction would roll back with nothing changed. With 256-bit keys the chance is negligible, so there is no
  retry.
- [The key is shown on the operator's terminal] → The same as `create`: it is printed once, and the operator must
  store it. Nothing in the gateway can recover it later.
- [Clock skew between the gateway host and PostgreSQL] → `key_rotated_at` comes from PostgreSQL's `now()`, like
  `created_at` and `revoked_at`, so the three are always on the same clock. The test's bracket uses the Mac's
  clock against a local container, so it allows one second either side.

## Migration Plan

1. `make db-migrate` applies `0004_tenant_key_rotated_at`. Check on the dev database that every existing tenant's
   `key_rotated_at` equals its `created_at`, that `alembic downgrade 0003` removes the column, and that upgrading
   again restores it.
2. Ship the new CLI code.
3. Rollback: downgrade to `0003`, which drops the column, and remove the `rotate` subcommand. Keys issued by
   `rotate` are ordinary digests and keep working.
