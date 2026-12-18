# Spec Delta: cost-accounting

## MODIFIED Requirements

### Requirement: One log row per chat completion
For every chat completion request that passes authentication and body validation, the gateway SHALL store exactly
one row in the PostgreSQL request log holding: request id, tenant, model, stand-in model, price profile, input
tokens, cached-prefix tokens, cache-write tokens, prefix hash, output tokens, a usage-estimated flag, latency in
milliseconds, projected cost in USD, route, cache-hit flag, stream flag, status and error type. The row MUST NOT
contain prompt or completion text.

#### Scenario: Non-streamed request logs a complete row
- **GIVEN** tenant `dev`, `LARGE_MODEL=llama3.2:3b`, `PRICE_PROFILE=claude-list-2026-12`, and a provider that answers with usage 7 prompt tokens and 3 completion tokens
- **WHEN** `dev` sends a valid non-streaming chat completion request
- **THEN** exactly one request-log row exists for that request
- **AND** it holds tenant `dev`, model `llama3.2:3b`, stand-in model `claude-sonnet-5-5`, price profile `claude-list-2026-12`, input tokens 7, cached-prefix tokens 0, cache-write tokens 0, output tokens 3, usage estimated false, route `large`, cache hit false, stream false, status `ok`, no error type, and a latency of 0 ms or more
- **AND** no column of the row contains the request's message text or the completion text

#### Scenario: Unauthenticated request is not logged
- **GIVEN** no tenant owns the key `ts_unknown`
- **WHEN** a client sends a chat completion request with `Authorization: Bearer ts_unknown`
- **THEN** the response status is 401
- **AND** the request log has no new row

### Requirement: Projected cost from the price table
Projected cost SHALL use the `PRICE_PROFILE` profile of the price file, the provider's exact input and output
counts, and the projected prompt cache's cached-prefix and cache-write counts. A model is priced as its
stand-in, or as itself when listed. Cost is uncached input × input rate + cached × cache-read rate + write ×
the `PROMPT_CACHE_TTL` cache-write rate + output × output rate, per million tokens. The row MUST store the
model, stand-in model and profile used.

#### Scenario: Projected cost from the price table
- **GIVEN** profile `claude-list-2026-12`, in which `llama3.2:3b` stands in for `claude-sonnet-5-5` priced at 2.00 input, 0.10 cache read and 10.00 output USD per million tokens
- **WHEN** a request to `llama3.2:3b` is recorded with 1,000 input tokens, of which 200 are cached-prefix tokens, and 500 output tokens
- **THEN** its projected cost is 0.00662 USD
- **AND** its stand-in model is `claude-sonnet-5-5` and its price profile is `claude-list-2026-12`

#### Scenario: A listed Claude model is priced as itself
- **GIVEN** profile `claude-list-2026-12`, which lists prices for `claude-haiku-5-5` (0.10 input, 0.50 output) and has no stand-in entry for it
- **WHEN** a request to `claude-haiku-5-5` is recorded with 1,000 input tokens and 1,000 output tokens
- **THEN** its stand-in model is `claude-haiku-5-5`
- **AND** its projected cost is 0.0006 USD

#### Scenario: Cache-write tokens are priced at the cache-write rate for the TTL
- **GIVEN** profile `claude-list-2026-12`, in which `claude-sonnet-5-5` costs 2.50 per million tokens for a 5-minute cache write and 4.00 for a 1-hour cache write
- **WHEN** a request to `llama3.2:3b` is recorded with 1,000 input tokens, of which 600 are cache-write tokens, and 500 output tokens
- **THEN** its projected cost is 0.0073 USD with `PROMPT_CACHE_TTL=5m`
- **AND** it is 0.0082 USD with `PROMPT_CACHE_TTL=1h`

#### Scenario: The provider's cached-token report is not used for cost
- **GIVEN** tenant `dev` and a provider that reports 632 prompt tokens, 621 of them cached, for a request without a stable prefix
- **WHEN** `dev` sends that request
- **THEN** its log row has cached-prefix tokens 0 and cache-write tokens 0
- **AND** its projected cost prices all 632 input tokens at the input rate
