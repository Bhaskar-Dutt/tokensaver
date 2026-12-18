# Spec Delta: usage-reporting

## MODIFIED Requirements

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
