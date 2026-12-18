# Tasks: add-tenant-key-rotation

## 1. Database: `key_rotated_at`

- [x] 1.1 Add migration `0004_tenant_key_rotated_at` (design decision 5): add `tenants.key_rotated_at TIMESTAMPTZ`
  as nullable, fill it from `created_at`, then make it `NOT NULL` with the server default `now()`. Downgrade drops
  it. Add the mapped column to `TenantRow`. On the dev database, run `make db-migrate` and check that every
  tenant's `key_rotated_at` equals its `created_at`; then check that `alembic downgrade 0003` removes the column
  and that upgrading again restores it.

## 2. Store: rotate a tenant's key

- [x] 2.1 Add `TenantRevokedError` next to `TenantNotFoundError`, and `rotate(name, *, reactivate=False) ->
  tuple[Tenant, str, bool]` to the `TenantStore` protocol. Implement it in `PostgresTenantStore` with the single
  `WITH old … UPDATE … RETURNING` statement of design decision 1, and the follow-up `SELECT` that only chooses
  between `TenantNotFoundError` and `TenantRevokedError`. Check with `make lint` that mypy accepts both stores as
  `TenantStore`.
- [x] 2.2 Add `rotate` to `InMemoryTenantStore` in `tests/fakes.py` with the same rules: a new key, the digest
  replaced, the id kept; a revoked tenant only with `reactivate=True`, which clears the revoked flag; otherwise
  `TenantRevokedError`; an unknown name raises `TenantNotFoundError`. Check that the existing tests still pass
  with `make test`.
- [x] 2.3 Add `test_creating_and_rotating_a_key_records_when_it_was_issued` (`db`-marked, through
  `PostgresTenantStore`), and check it passes: after create, `key_rotated_at` equals `created_at`; after rotate,
  it lies between `datetime.now(UTC)` read just before and just after the rotation (one second of slack either
  side) and `created_at` is unchanged; after revoke it still holds the rotation time.

## 3. CLI: `tokensaver tenants rotate <name> [--reactivate]`

- [x] 3.1 Add the `rotate` subcommand with its `--reactivate` flag to `build_parser`, and its branch to
  `run_tenants`, catching `TenantRevokedError` with `TenantNotFoundError`. Use the output and exit statuses of
  design decision 4 (the key on the last line of standard output). Leave `create` and `revoke` unchanged.
- [x] 3.2 Check the command by hand on the dev database with a scratch tenant that is never used for a request, so
  no `request_log` row references it. Do not print its key into the conversation: send each command's standard
  output to a file in the scratchpad and report only line counts and exit statuses.
  - `uv run tokensaver tenants create scratch`, then `uv run tokensaver tenants rotate scratch`: exit 0;
  - `uv run tokensaver tenants revoke scratch`, then `uv run tokensaver tenants rotate scratch`: exit 1 with the
    `--reactivate` error, and the row unchanged;
  - `uv run tokensaver tenants rotate scratch --reactivate`: exit 0, and the tenant active again;
  - `uv run tokensaver tenants rotate nobody`: exit 1 with `error: no such tenant: nobody`.

  Then delete the scratch tenant. Show the reviewer this block and wait for approval before running it, with
  `psql -v ON_ERROR_STOP=1`. If any number of rows other than 1 would be deleted, it raises and the whole block
  rolls back:

  ```sql
  DO $$
  DECLARE n int;
  BEGIN
    DELETE FROM tenants WHERE name = 'scratch';
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 1 THEN
      RAISE EXCEPTION 'expected 1 tenant row, got %', n;
    END IF;
  END $$;
  ```

  Afterwards, show that no tenant named `scratch` remains and that the other tenants are unchanged.
- [x] 3.3 Add these PostgreSQL tests (`db`-marked) to `tests/test_tenants.py`, and check they pass:
  - `test_rotating_after_revoke_gives_a_working_key`: create, revoke, `rotate acme --reactivate`; the new key is
    active for the same tenant id, and the row holds only its digest;
  - `test_rotate_of_a_revoked_tenant_without_reactivate_is_refused`: exit 1, standard error names acme as revoked
    and the `--reactivate` flag, standard output is empty, and the whole row is identical before and after;
  - `test_rotating_an_unknown_tenant_changes_nothing`: the `tenants` table is identical before and after, acme's
    key still authenticates, standard output is empty, and standard error is `error: no such tenant: nobody`;
  - `test_the_rotated_key_is_never_written_to_logs`: as in design decision 6, including the control that the
    statement log recorded the new key's digest.
- [x] 3.4 Check that each new test fails when the behavior it covers is broken, then restore the code:
  - a rotation that leaves `revoked_at` set fails `test_rotating_after_revoke_gives_a_working_key`;
  - a rotation that ignores `--reactivate` and always reactivates fails
    `test_rotate_of_a_revoked_tenant_without_reactivate_is_refused`;
  - a rotation that creates the missing tenant (an upsert) fails `test_rotating_an_unknown_tenant_changes_nothing`;
  - a `log.info` of the new key in `rotate` fails `test_the_rotated_key_is_never_written_to_logs`;
  - a rotation that does not set `key_rotated_at` fails
    `test_creating_and_rotating_a_key_records_when_it_was_issued`.
- [x] 3.5 Document `uv run tokensaver tenants rotate <name> [--reactivate]` in README's tenant commands: it prints a
  new key once, the old key stops working immediately, and a revoked tenant needs `--reactivate`, which also makes
  it active again. Note `key_rotated_at` where README describes the `tenants` table. Check that the README
  commands match `uv run tokensaver tenants rotate --help`.

## 4. Gateway: the old key is rejected

- [x] 4.1 Add `test_the_old_key_is_rejected_after_rotate` through `running_gateway`: rotate acme in its in-memory
  store; a request with the old key gets 401 with code `invalid_api_key` and the fake provider records no call; a
  request with the new key gets 200 and its log row has acme's tenant id. Check that it passes with no change to
  the gateway code.

## 5. Done

- [x] 5.1 Tests pass (`make test`), and each of the 6 scenarios in this change's delta spec has a test of the same
  name.
- [x] 5.2 `make lint` passes (ruff, format check, and mypy on `src`, `tests` and `scripts`).
- [x] 5.3 The evals for this change pass. No eval suite exists until `add-eval-harness`, and this change has no
  model behavior to evaluate. Every scenario is covered by pytest, so this is satisfied by 5.1. Record that in
  the archive notes.
- [x] 5.4 Docs updated: `README.md` as in 3.5. `CLAUDE.md` and `.env.example` need no change (the tenants CLI is
  not a `make` target, and there is no new setting); confirm that, and record it in the archive notes.

## Workflow follow-up

- Human review of the proposal, then apply, verify and archive (`openspec-apply-change`,
  `openspec-verify-change`, `openspec-archive-change`; the `/opsx:*` commands are not installed).
- Any later change that caches tenant lookups must invalidate the cache on `rotate` and `revoke` (design, Risks).

## Archive notes

- Evals (5.3): no eval suite exists until `add-eval-harness`, and this change has no model behavior to evaluate.
  All 6 scenarios in the delta spec are covered by pytest tests of the same name (5.1).
- Docs (5.4): README's tenant section documents `rotate`, `--reactivate` and `key_rotated_at`. `CLAUDE.md` and
  `.env.example` are unchanged: the tenants CLI is not a `make` target, and there is no new setting.
- Migration 0004 (1.1), 2026-12-18, dev database: both existing tenants (`dev`, `bench`) got `key_rotated_at`
  equal to `created_at`; `alembic downgrade 0003` removed the column and upgrading again restored it.
- Hand check (3.2), dev database, scratch tenant: create and rotate exited 0; rotate of the revoked tenant without
  `--reactivate` exited 1 with the row unchanged (same key digest, `revoked_at` and `key_rotated_at`); rotate with
  `--reactivate` exited 0 and made it active; `rotate nobody` exited 1. The three keys issued were distinct, the
  active digest was the last key's, and no key was printed outside the scratchpad, whose files were deleted.
  The scratch tenant (id 6, no request-log rows) was then deleted on 2026-12-18 with the reviewer-approved,
  count-checked DO block; `dev` and `bench` were unchanged (whole-row fingerprints before and after).
- Each new test was checked to fail when its behavior is broken (3.4): leaving `revoked_at` set, ignoring
  `--reactivate`, upserting a missing tenant, logging the key, and not setting `key_rotated_at`.
- Changed during apply: `rotate` returns `(tenant, key, was_revoked)` and reads the old row through a CTE, because
  PostgreSQL 16 has no `RETURNING OLD` (design decision 1).
- Changed after verify: the tenant tests check that a key authenticates through `PostgresTenantStore.get_active`,
  the lookup the gateway uses, instead of hand-written SQL (create, revoke and rotation tests; the `_active_tenant`
  helper is gone). Design decision 7 now says the issue-time test brackets the rotation.
