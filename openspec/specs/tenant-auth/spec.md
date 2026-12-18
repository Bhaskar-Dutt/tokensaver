# tenant-auth Specification

## Purpose

Identifies which tenant sent each request, using an API key in the `Authorization` header, so later changes can
account and budget per tenant. Keys are never stored in plain text.

## Requirements

### Requirement: Bearer API key authentication
Every request to `POST /v1/chat/completions` MUST carry `Authorization: Bearer <api key>` matching an active (not revoked) tenant key.
Otherwise the gateway MUST return 401 with error type `invalid_request_error` and code `invalid_api_key`, and MUST
NOT call the provider.

#### Scenario: Valid key is accepted
- **GIVEN** a tenant "acme" with an active API key
- **WHEN** a request to `POST /v1/chat/completions` carries `Authorization: Bearer <acme key>`
- **THEN** the request reaches the provider
- **AND** the request is attributed to tenant "acme"

#### Scenario: Unknown key is rejected with 401
- **GIVEN** no tenant has the key `ts_unknown`
- **WHEN** a request carries `Authorization: Bearer ts_unknown`
- **THEN** the response status is 401 and the error code is `invalid_api_key`
- **AND** the provider is not called

#### Scenario: Missing Authorization header is rejected with 401
- **GIVEN** the gateway is running
- **WHEN** a request to `POST /v1/chat/completions` has no `Authorization` header
- **THEN** the response status is 401 and the error code is `invalid_api_key`

#### Scenario: Revoked key is rejected with 401
- **GIVEN** a tenant whose key was revoked
- **WHEN** a request carries that key
- **THEN** the response status is 401 and the error code is `invalid_api_key`

### Requirement: Keys stored only as hashes
The system MUST store only the SHA-256 hex digest of each API key in the PostgreSQL `tenants` table, never the key
itself, and SHALL look keys up by that digest.

#### Scenario: Created key is stored only as a hash
- **GIVEN** a running PostgreSQL with migrations applied
- **WHEN** a tenant is created and its key is returned
- **THEN** the `tenants` row holds the SHA-256 hex digest of the key
- **AND** no column of the row contains the key itself

### Requirement: Key management command
The system SHALL provide `tokensaver tenants create <name>`, which generates a random key (prefix `ts_` plus at
least 32 bytes of URL-safe randomness) and prints it exactly once, and `tokensaver tenants revoke <name>`, which
marks the tenant's key revoked.

#### Scenario: Creating a tenant prints its key once
- **GIVEN** a running PostgreSQL with migrations applied
- **WHEN** `tokensaver tenants create acme` runs
- **THEN** it prints a key starting with `ts_` that authenticates as tenant "acme"
- **AND** creating "acme" a second time fails with a "tenant already exists" message

#### Scenario: Revoking a tenant disables its key
- **GIVEN** tenant "acme" with an active key
- **WHEN** `tokensaver tenants revoke acme` runs
- **THEN** the key no longer authenticates

### Requirement: Key rotation
The system SHALL provide `tokensaver tenants rotate <name>`. It gives an existing tenant a new random key in the
same format as `create`, prints it exactly once on standard output, and stores only its SHA-256 digest. Every
previous key MUST stop authenticating from the next request on. A revoked tenant MUST be rotated only with
`--reactivate`, which makes it active again. Without it, and for an unknown tenant, rotate MUST fail and change
nothing. The new key MUST NOT appear in any log entry.

#### Scenario: Rotating after revoke gives a working key
- **GIVEN** a running PostgreSQL with migrations applied, and tenant "acme" whose key was revoked
- **WHEN** `tokensaver tenants rotate acme --reactivate` runs
- **THEN** it exits with status 0 and prints a key starting with `ts_`, exactly once
- **AND** a request carrying the new key is accepted and attributed to tenant "acme", with the same tenant id as before
- **AND** the `tenants` row holds the SHA-256 hex digest of the new key, and no column of the row contains the key itself

#### Scenario: Rotate of a revoked tenant without --reactivate is refused
- **GIVEN** a running PostgreSQL with migrations applied, and tenant "acme" whose key was revoked
- **WHEN** `tokensaver tenants rotate acme` runs without `--reactivate`
- **THEN** it exits with status 1, prints an error on standard error that names tenant "acme" as revoked and the `--reactivate` flag, and prints nothing on standard output
- **AND** acme's `tenants` row is unchanged: the same key digest, still revoked, and the same `key_rotated_at`

#### Scenario: The old key is rejected after rotate
- **GIVEN** tenant "acme" with an active key `K1`
- **WHEN** acme's key is rotated to `K2`, and a request to `POST /v1/chat/completions` then carries `Authorization: Bearer K1`
- **THEN** the response status is 401 and the error code is `invalid_api_key`
- **AND** the provider is not called
- **AND** a request carrying `K2` is accepted and attributed to tenant "acme"

#### Scenario: Rotating an unknown tenant changes nothing
- **GIVEN** a running PostgreSQL with migrations applied, tenant "acme" with an active key, and no tenant named "nobody"
- **WHEN** `tokensaver tenants rotate nobody` runs
- **THEN** it exits with status 1, prints `error: no such tenant: nobody` on standard error and prints nothing on standard output
- **AND** the `tenants` table is unchanged, and acme's key still authenticates

#### Scenario: The rotated key is never written to logs
- **GIVEN** tenant "acme", and logging at DEBUG for every logger, including the database driver's statement log
- **WHEN** `tokensaver tenants rotate acme` runs
- **THEN** no log entry contains the new key
- **AND** the new key appears exactly once on standard output and not on standard error

### Requirement: Key issue time
Each tenant row SHALL record in `key_rotated_at` when its current key was issued, as a UTC timestamp. Creating a
tenant MUST set it to the tenant's creation time, and rotating its key MUST set it to the time of the rotation.
Revoking a key and a refused rotation MUST NOT change it.

#### Scenario: Creating and rotating a key records when it was issued
- **GIVEN** a running PostgreSQL with migrations applied
- **WHEN** tenant "acme" is created, then its key is rotated, then it is revoked
- **THEN** after the create, acme's `key_rotated_at` equals its `created_at`
- **AND** after the rotation, `key_rotated_at` is a UTC timestamp between the times just before and just after the rotation, and `created_at` is unchanged
- **AND** after the revoke, `key_rotated_at` still holds the rotation time
