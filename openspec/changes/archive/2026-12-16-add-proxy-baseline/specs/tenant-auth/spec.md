# Spec Delta: tenant-auth

## Purpose

Identifies which tenant sent each request, using an API key in the `Authorization` header, so later changes can
account and budget per tenant. Keys are never stored in plain text.

## ADDED Requirements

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
