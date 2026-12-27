# cost-accounting Specification

## Purpose
One trusted record per chat completion of who asked, which model answered, how many tokens it used and what it
would have cost at Claude list prices, so every cost-saving feature can be measured against the same numbers.

## Requirements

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

### Requirement: Request id
Every chat completion response SHALL carry an `X-Request-ID` header holding an id the gateway generated for that
request, unique across requests, and the request's log row MUST store the same id. An `X-Request-ID` header sent
by the client MUST NOT be used as the id.

#### Scenario: Response request id matches the log row
- **GIVEN** tenant `dev` and a provider that answers normally
- **WHEN** `dev` sends one non-streaming and one streaming chat completion request
- **THEN** each response has an `X-Request-ID` header
- **AND** the two ids differ, and each equals the request id of that request's log row

#### Scenario: Client-supplied request id is replaced
- **GIVEN** tenant `dev` and a provider that answers normally
- **WHEN** `dev` sends a chat completion request with the header `X-Request-ID: client-123`
- **THEN** the response's `X-Request-ID` is not `client-123`
- **AND** the log row's request id equals the response's `X-Request-ID`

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

### Requirement: Models without a price are rejected
The gateway MUST refuse to start when `PRICE_PROFILE` names no profile in the price file, or when `LARGE_MODEL` has
neither a stand-in nor its own prices in that profile; the error MUST name the model or profile. Recording a
request for any model that cannot be priced MUST fail instead of storing a projected cost of zero.

#### Scenario: Local model without a stand-in is rejected
- **GIVEN** `LARGE_MODEL=llama3.1:8b`, which has no stand-in and no prices in profile `claude-list-2026-12`
- **WHEN** the gateway app starts
- **THEN** startup fails with an error naming `llama3.1:8b` and `claude-list-2026-12`

#### Scenario: Unknown price profile is rejected
- **GIVEN** `PRICE_PROFILE=no-such-profile`, which the price file does not define
- **WHEN** the gateway app starts
- **THEN** startup fails with an error naming `no-such-profile`

#### Scenario: Recording an unpriced model fails
- **GIVEN** profile `claude-list-2026-12`
- **WHEN** a request to `mistral:7b`, which has no stand-in and no prices, is priced
- **THEN** pricing fails with an error naming `mistral:7b`
- **AND** no row with a projected cost of zero is stored for it

### Requirement: Cache hits cost nothing
A request answered from a cache SHALL be logged with route `cache`, cache hit true and a projected cost of exactly
0, whatever its token counts. The route MUST be `cache` if and only if the cache-hit flag is true.

#### Scenario: Cache hit costs zero
- **GIVEN** profile `claude-list-2026-12`
- **WHEN** a request for `llama3.2:3b` answered from the cache is recorded with 1,000 input tokens and 500 output tokens
- **THEN** its row has route `cache`, cache hit true and projected cost 0
- **AND** its token counts are stored as given

### Requirement: Streamed requests are recorded when the stream ends
A streamed request SHALL be recorded once, when its stream ends, using the usage the provider reported in the
stream, whether or not the client asked for the usage chunk. Its token counts and projected cost MUST equal those
of a non-streamed request with the same usage, and both MUST fill the same log fields.

#### Scenario: Streamed request logs correct tokens and cost
- **GIVEN** tenant `dev` and a provider whose stream reports usage of 7 prompt tokens and 2 completion tokens in its final chunk
- **WHEN** `dev` sends a streaming chat completion request and reads the stream to `data: [DONE]`
- **THEN** exactly one log row exists for the request, with input tokens 7, output tokens 2, usage estimated false, stream true and status `ok`
- **AND** its projected cost is 0.000034 USD

#### Scenario: Streamed usage is logged when the client did not ask for it
- **GIVEN** tenant `dev` and a provider whose stream reports usage of 7 prompt tokens and 2 completion tokens
- **WHEN** `dev` sends a streaming request without `stream_options.include_usage` and reads the stream to the end
- **THEN** the client receives no usage-only chunk
- **AND** the log row has input tokens 7, output tokens 2 and usage estimated false

#### Scenario: Non-streamed and streamed requests produce the same log fields
- **GIVEN** tenant `dev` and a provider that reports usage of 7 prompt tokens and 3 completion tokens both as a completion and as a stream
- **WHEN** `dev` sends the same request once without streaming and once streaming, reading the stream to the end
- **THEN** both rows have the same set of filled fields
- **AND** both have the same tenant, model, stand-in model, price profile, token counts, usage-estimated flag, projected cost, route, cache-hit flag and status, and differ only in request id, stream flag, latency and creation time

#### Scenario: Completed stream closed by the client is recorded once
- **GIVEN** tenant `dev` and a streamed request whose provider reports usage of 7 prompt tokens and 2 completion tokens
- **WHEN** the stream is both completed and closed by the client
- **THEN** exactly one usage record exists for that request id
- **AND** it holds the exact usage, input tokens 7 and output tokens 2, with status `ok`

### Requirement: Estimated usage when a stream ends early
When a stream ends before the provider reported its usage (the client disconnects, the provider fails mid-stream
or the request times out), its row SHALL hold input tokens estimated from the request's message text and output
tokens estimated from the text already streamed, each ceil(characters / 3.5), with usage estimated true. Projected
cost MUST use these estimates.

#### Scenario: Disconnected stream logs an estimated row
- **GIVEN** tenant `dev`, a request whose messages hold 70 characters of text, and a provider that streams 5 chunks of 7 characters each and then waits without ending
- **WHEN** `dev` reads the 5 content chunks and then disconnects
- **THEN** one log row exists with status `cancelled`, usage estimated true, input tokens 20 and output tokens 10
- **AND** its projected cost is the price-table cost of 20 input and 10 output tokens
- **AND** the provider's stream is closed

#### Scenario: Stream failing midway logs an estimated row
- **GIVEN** tenant `dev`, a request whose messages hold 70 characters of text, and a provider that streams one 7-character chunk and then fails with an upstream error
- **WHEN** `dev` reads the stream to its end
- **THEN** the stream ends with an OpenAI-style error event
- **AND** one log row exists with status `error`, error type `provider_error`, usage estimated true, input tokens 20 and output tokens 2

### Requirement: Failed requests are logged at zero cost
A chat completion that fails before any output reached the client SHALL be logged with status `error`, the
OpenAI error type the client received, zero input, cached-prefix and output tokens, usage estimated false and a
projected cost of 0.

#### Scenario: Provider error is logged with zero cost
- **GIVEN** tenant `dev` and a provider that fails with an upstream HTTP 500
- **WHEN** `dev` sends a non-streaming chat completion request
- **THEN** the response status is 502
- **AND** one log row exists with status `error`, error type `provider_error`, zero tokens and projected cost 0

#### Scenario: Stream timing out before its first chunk is logged with zero cost
- **GIVEN** tenant `dev`, `REQUEST_TIMEOUT_S` of 0.2 seconds, and a provider whose stream never sends a chunk
- **WHEN** `dev` sends a streaming chat completion request
- **THEN** the response status is 504
- **AND** one log row exists with status `error`, error type `timeout`, stream true, zero tokens and projected cost 0

### Requirement: Logging never fails a request
If the log write fails or exceeds `USAGE_WRITE_TIMEOUT_S`, the client SHALL get the response it would get with
logging working. Either MUST be logged at ERROR level with the request id and never the request's text; a timeout
MUST also log the unsaved usage and increment `usage_write_timeouts_total`. `USAGE_WRITE_TIMEOUT_S` MUST be above 0
and at most 5 seconds, or the gateway MUST refuse to start.

#### Scenario: Log write failure does not fail the request
- **GIVEN** tenant `dev`, a provider that answers normally, and a request log whose writes raise an error
- **WHEN** `dev` sends a non-streaming chat completion request
- **THEN** the response status is 200 with the provider's completion
- **AND** the gateway's error log records the failed write with the request id

#### Scenario: Slow log write is abandoned after the timeout
- **GIVEN** tenant `dev`, `USAGE_WRITE_TIMEOUT_S` of 0.2 seconds, a provider that answers at once, and a request log whose writes never finish
- **WHEN** `dev` sends a non-streaming chat completion request
- **THEN** the response status is 200 and the response arrives within 1 second
- **AND** an ERROR entry records the timed-out write with the request id and the unsaved usage
- **AND** `usage_write_timeouts_total` increases by 1

#### Scenario: Slow usage write after a disconnect ends the request
- **GIVEN** tenant `dev`, `USAGE_WRITE_TIMEOUT_S` of 0.2 seconds, a request log whose writes never finish, and a stream whose client disconnects after the first chunk
- **WHEN** the usage write is slower than the timeout
- **THEN** the request ends within 1 second of the disconnect
- **AND** an ERROR entry is logged with the request id and the unsaved usage
- **AND** `usage_write_timeouts_total` increases by 1

#### Scenario: Write timeout outside the allowed range is rejected
- **GIVEN** `USAGE_WRITE_TIMEOUT_S` set to 0, or to 5.5
- **WHEN** the gateway starts
- **THEN** it refuses to start with a configuration error that names `USAGE_WRITE_TIMEOUT_S` and its allowed range, greater than 0 and at most 5 seconds
- **AND** with `USAGE_WRITE_TIMEOUT_S` set to 5 the gateway starts

### Requirement: Fixed answers cost nothing
A chat completion the gateway answers or refuses without calling the provider SHALL be logged with route `fixed`:
fixed answers from `live-account-context`, and customer-signature rejections. Such a row MUST hold zero input,
cached-prefix, cache-write and output tokens, no prefix hash, cache hit false, usage estimated false and a
projected cost of exactly 0. Its model column names `LARGE_MODEL`, the model the request would have used.

#### Scenario: A fixed answer is logged at zero cost
- **GIVEN** profile `claude-list-2026-12` and `LARGE_MODEL=llama3.2:3b`
- **WHEN** a live request without a customer gets the sign-in answer
- **THEN** its one row has route `fixed`, cache hit false, status `ok`, all token counts 0, no prefix hash and projected cost 0

#### Scenario: A customer-signature rejection is logged at zero cost
- **GIVEN** customer signing enabled
- **WHEN** a request with a wrong customer signature is rejected with 401
- **THEN** its one row has route `fixed`, status `refused`, error type `invalid_customer_signature`, all token counts 0 and projected cost 0

### Requirement: Account outcome and customer hash in the log row
Each request-log row SHALL hold `account_outcome`: `answered`, `signed_out`, `sign_in`, `not_found`, `no_records` or
`unavailable` for a live request, and empty for a static or rejected request. It MUST also hold `customer_hash` when the request
had a verified customer, else empty. Rows written before this change keep both empty.

#### Scenario: A signed live answer logs its outcome and customer hash
- **GIVEN** a request signed for `C-0001` by tenant `acme`, classified live and answered by the provider from account data
- **WHEN** it is recorded
- **THEN** its row has route `large`, `account_outcome` `answered` and `customer_hash` equal to the hex HMAC-SHA256 of `<acme's id>:C-0001` under `CUSTOMER_ID_HASH_SALT`
- **AND** no column holds `C-0001`

#### Scenario: A static request logs no outcome
- **GIVEN** a request classified static with no customer headers
- **WHEN** it is recorded
- **THEN** its row has empty `account_outcome` and empty `customer_hash`
