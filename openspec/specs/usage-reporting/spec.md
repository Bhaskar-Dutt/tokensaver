# usage-reporting Specification

## Purpose
Lets each tenant see its own tokens and projected cost per day, so spend can be checked against the price table
without database access, and is never mistaken for real money spent.

## Requirements

### Requirement: Daily usage report
`GET /v1/usage` SHALL return, for each UTC day from `from` to `to` inclusive, the calling tenant's request count,
estimated-usage request count, input, cached-prefix, cache-write and output tokens and projected cost in USD, plus
the same totals for the whole range. Every day in the range MUST appear, with zeros on days without requests. Only
the caller's log rows count.

#### Scenario: Daily totals for the calling tenant
- **GIVEN** tenant `dev` has two log rows on 2026-12-14 (input 7 and 3, output 2 and 1, projected cost 0.000034 and 0.000016 USD) and one on 2026-12-15 (input 10, output 5, one with usage estimated), and tenant `other` has one row on 2026-12-14
- **WHEN** `dev` calls `GET /v1/usage?from=2026-12-14&to=2026-12-15`
- **THEN** the response status is 200 with `object` `usage_report`, `tenant` `dev`, `from` `2026-12-14`, `to` `2026-12-15` and `timezone` `UTC`
- **AND** `days` is `[{"date": "2026-12-14", "requests": 2, "estimated_requests": 0, "input_tokens": 10, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 3, "projected_cost_usd": 0.00005}, {"date": "2026-12-15", "requests": 1, "estimated_requests": 1, ...}]`
- **AND** `total` sums both days and includes nothing from tenant `other`

#### Scenario: Days without requests are reported as zeros
- **GIVEN** tenant `dev` has log rows only on 2026-12-01 and 2026-12-03
- **WHEN** `dev` calls `GET /v1/usage?from=2026-12-01&to=2026-12-03`
- **THEN** `days` lists 2026-12-01, 2026-12-02 and 2026-12-03 in date order
- **AND** the 2026-12-02 entry has every count, token total and projected cost equal to 0

#### Scenario: Rows are grouped by UTC day
- **GIVEN** tenant `dev` has a log row created at 2026-12-14T23:30:00-05:00 (2026-12-15T04:30:00Z)
- **WHEN** `dev` calls `GET /v1/usage?from=2026-12-14&to=2026-12-15`
- **THEN** that row is counted on 2026-12-15, not 2026-12-14

#### Scenario: Cache-write tokens are reported per day
- **GIVEN** tenant `dev` has two log rows on 2026-12-14, one with 600 cache-write tokens and one with 600 cached-prefix tokens
- **WHEN** `dev` calls `GET /v1/usage?from=2026-12-14&to=2026-12-14`
- **THEN** the 2026-12-14 entry has `cache_write_input_tokens` 600 and `cached_input_tokens` 600
- **AND** `total` has the same two values

### Requirement: Usage is labelled as projected cost
Every usage report SHALL state that its costs are projected, not spent: it MUST carry
`"cost_basis": "projected at Claude list prices"` and `"currency": "USD"`, including when the range has no
requests.

#### Scenario: Report is labelled as projected even when empty
- **GIVEN** tenant `dev` has no log rows
- **WHEN** `dev` calls `GET /v1/usage?from=2026-12-01&to=2026-12-02`
- **THEN** the response has `cost_basis` `projected at Claude list prices` and `currency` `USD`
- **AND** `total` has `requests` 0 and `projected_cost_usd` 0

### Requirement: Tenants see only their own usage
`GET /v1/usage` SHALL require a tenant API key as a bearer token, rejected as for chat completions when missing,
unknown or revoked. The `tenant` parameter is optional; when given it MUST equal the caller's tenant name,
otherwise the gateway MUST answer 403 with an OpenAI-style `permission_error` body and no usage data.

#### Scenario: Usage of another tenant is forbidden
- **GIVEN** tenants `dev` and `other`, both with log rows
- **WHEN** `dev` calls `GET /v1/usage?tenant=other`
- **THEN** the response status is 403 with an OpenAI-style error body of type `permission_error`
- **AND** the body contains no usage data

#### Scenario: Naming the calling tenant is allowed
- **GIVEN** tenant `dev` with log rows
- **WHEN** `dev` calls `GET /v1/usage?tenant=dev&from=2026-12-14&to=2026-12-15`
- **THEN** the response status is 200 with `tenant` `dev`

#### Scenario: Usage without an API key is rejected
- **GIVEN** a running gateway
- **WHEN** a client calls `GET /v1/usage` without an `Authorization` header
- **THEN** the response status is 401 with error code `invalid_api_key`

### Requirement: Date range parameters
`from` and `to` SHALL be `YYYY-MM-DD` UTC dates, inclusive. `from` MUST default to the first day of the current
UTC month and `to` to the current UTC date. A malformed date, `from` after `to`, or a range of more than 366 days
MUST be rejected with 400 and an OpenAI-style `invalid_request_error` naming the parameter.

#### Scenario: Default range is the current month
- **GIVEN** the current UTC date is 2026-12-16 and tenant `dev`
- **WHEN** `dev` calls `GET /v1/usage` without `from` or `to`
- **THEN** the response has `from` `2026-12-01` and `to` `2026-12-16`
- **AND** `days` has 16 entries

#### Scenario: Invalid date range is rejected
- **GIVEN** tenant `dev`
- **WHEN** `dev` calls `GET /v1/usage?from=2026-12-15&to=2026-12-01`, `GET /v1/usage?from=2026-13-01`, or `GET /v1/usage?from=2025-01-01&to=2026-12-31`
- **THEN** each response status is 400 with error type `invalid_request_error`
- **AND** each error's `param` names the offending parameter
