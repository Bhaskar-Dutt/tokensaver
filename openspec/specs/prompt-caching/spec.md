# prompt-caching Specification

## Purpose
Keeps every prompt in a stable-prefix-then-variable shape and projects what Claude's prompt cache would bill for
repeated prefixes, so the projected cost at Claude list prices reflects real cache writes and reads.

## Requirements

### Requirement: Stable prefix layout
The gateway SHALL send every prompt as a stable prefix, then the variable part. The stable prefix is the
request's tool definitions, its leading system and developer messages, then the gateway's context block when
supplied. Anything the gateway adds that varies per request MUST come after it: customer-specific data (one
customer's orders, payments, refunds, invoices or account) MUST go just before the last user message. The gateway
MUST NOT reorder the client's messages.

#### Scenario: Context block is placed between the system prompt and the conversation
- **GIVEN** a request whose messages are a system message `S` and a user message `U`, and a gateway context block `C`
- **WHEN** the gateway builds the prompt for the provider
- **THEN** the provider receives the messages in the order `S`, then `C` as a system message, then `U`
- **AND** the stable prefix is `S` followed by `C`

#### Scenario: Client messages are never reordered
- **GIVEN** a request whose messages are system `A`, user `U1`, system `B` and user `U2`, in that order
- **WHEN** the gateway builds the prompt for the provider
- **THEN** the provider receives the messages in the same order
- **AND** the stable prefix is only system `A`

#### Scenario: Customer data does not change the prefix hash
- **GIVEN** a request whose messages are system `S`, user `U1`, assistant `A1` and user `U2`, and a customer-data block `D` for customer `C-0001` from the mock account service
- **WHEN** the gateway builds the prompt once with `D` and once without it
- **THEN** both prompts have the same stable prefix and the same prefix hash
- **AND** the prompt with `D` sends `S`, `U1`, `A1`, then `D` as a system message, then `U2`

### Requirement: Prefix hash
Each request with a stable prefix SHALL be identified by a prefix hash: a SHA-256 hex digest of a canonical form
of its stable prefix. Requests with identical stable prefixes MUST get the same hash, whatever their variable
parts, and any change to the stable prefix MUST change the hash. The hash is stored on the request's log row; a
request without a stable prefix has none.

#### Scenario: A changed prefix gets a new prefix hash
- **GIVEN** tenant `dev` and three requests: the first two have the same system prompt and different user questions, and the third has the same system prompt with one character changed
- **WHEN** `dev` sends the three requests
- **THEN** the first two log rows have the same prefix hash
- **AND** the third row's prefix hash differs from it

#### Scenario: A request without a stable prefix has no prefix hash
- **GIVEN** tenant `dev` and a request with only a user message and no tools
- **WHEN** `dev` sends it
- **THEN** its log row has no prefix hash, cached-prefix tokens 0 and cache-write tokens 0
- **AND** the provider received no prefix-only call

### Requirement: Projected prompt cache
The gateway SHALL project Claude's prompt cache per stand-in model, prefix hash and cache scope. A request whose
prefix has a readable entry reads it: its prefix tokens are cached-prefix tokens. Otherwise it writes it: its
prefix tokens are cache-write tokens. An entry lives for `PROMPT_CACHE_TTL` (`5m` default, or `1h`) from the start
of the request that wrote or last read it. A prefix below the price file's minimum MUST never be
cached. Any other `PROMPT_CACHE_TTL` MUST stop startup.

#### Scenario: Two requests with the same prefix report the same prefix hash and cached-prefix tokens on the second
- **GIVEN** tenant `dev`, `PROMPT_CACHE_TTL=5m`, a system prompt whose prefix measures 600 tokens, and a provider that reports 632 prompt tokens and 10 completion tokens
- **WHEN** `dev` sends two requests with that system prompt and different user questions, one minute apart
- **THEN** both log rows have the same prefix hash
- **AND** the first row has cache-write tokens 600 and cached-prefix tokens 0
- **AND** the second row has cached-prefix tokens 600 and cache-write tokens 0

#### Scenario: Projected cost uses cache_read for cached-prefix tokens
- **GIVEN** the two requests of the previous scenario, priced as `claude-sonnet-5-5` (2.00 input, 2.50 cache write, 0.10 cache read, 10.00 output USD per million tokens)
- **WHEN** both are recorded
- **THEN** the first row's projected cost is 0.001664 USD (32 input, 600 cache-write, 10 output tokens)
- **AND** the second row's projected cost is 0.000224 USD (32 input, 600 cached-prefix, 10 output tokens), against 0.001364 USD without prompt caching

#### Scenario: Cache read refreshes TTL
- **GIVEN** tenant `dev`, `PROMPT_CACHE_TTL=5m` and a system prompt whose prefix measures 600 tokens
- **WHEN** `dev` sends requests with that system prompt starting at t0, t0 + 4 minutes and t0 + 8 minutes
- **THEN** the first row has cache-write tokens 600
- **AND** the second and third rows have cached-prefix tokens 600 and cache-write tokens 0, because the read at t0 + 4 minutes restarted the lifetime

#### Scenario: Cache entry expires after TTL from request start
- **GIVEN** tenant `dev`, `PROMPT_CACHE_TTL=5m` and a system prompt whose prefix measures 600 tokens
- **WHEN** `dev` sends a request with that system prompt starting at t0, and another starting at t0 + 5 minutes + 1 second
- **THEN** both rows have cache-write tokens 600 and cached-prefix tokens 0

#### Scenario: A prefix below the minimum is never cached
- **GIVEN** tenant `dev` and a system prompt whose prefix measures 400 tokens, below the 512-token minimum for `claude-sonnet-5-5`
- **WHEN** `dev` sends two requests with that system prompt, one minute apart
- **THEN** both rows have the same prefix hash
- **AND** both have cached-prefix tokens 0 and cache-write tokens 0

#### Scenario: Unknown prompt-cache TTL is rejected
- **GIVEN** `PROMPT_CACHE_TTL=10m`
- **WHEN** the gateway app starts
- **THEN** startup fails with an error naming `PROMPT_CACHE_TTL` and the allowed values `5m` and `1h`

### Requirement: Cache entries become readable when the response starts
A written entry SHALL become readable only when the writing request's response starts: a non-streamed reply is
received, or a stream's first chunk arrives. Requests that start before then MUST be projected as writes, and a
request that fails before its response starts MUST NOT make its entry readable.

#### Scenario: Two simultaneous first requests are both projected as cache writes
- **GIVEN** tenant `dev`, `PROMPT_CACHE_TTL=5m`, a system prompt never seen before whose prefix measures 600 tokens, and a provider that holds its responses until both requests have started
- **WHEN** `dev` sends two requests with that system prompt at the same moment, and a third after both responses have started
- **THEN** the first two rows both have cache-write tokens 600 and cached-prefix tokens 0
- **AND** the third row has cached-prefix tokens 600 and cache-write tokens 0

#### Scenario: A failed request does not make its prefix cached
- **GIVEN** tenant `dev`, a system prompt never seen before whose prefix measures 600 tokens, and a provider whose first chat call fails with an upstream error before any response starts
- **WHEN** `dev` sends a request with that system prompt, and then a second one
- **THEN** the first row has status `error` and no input, cached-prefix or cache-write tokens
- **AND** the second row has cache-write tokens 600 and cached-prefix tokens 0

#### Scenario: Stream failing after first chunk still marks prefix
- **GIVEN** tenant `dev`, a system prompt never seen before whose prefix measures 600 tokens, and a provider that streams one chunk and then fails with an upstream error
- **WHEN** `dev` sends a streaming request with that system prompt, and a second request one minute later
- **THEN** the first row has status `error`
- **AND** the second row has cached-prefix tokens 600 and cache-write tokens 0, because the first response had started and Claude would have written the cache

### Requirement: Prompt-cache scope
The projected cache SHALL be shared according to `PROMPT_CACHE_SCOPE`.
- `workspace` (the default) shares entries among all tenants, as one Claude workspace would.
- `tenant` keeps separate entries per tenant, as if each tenant had its own workspace.

Prefix token counts are shared in both scopes. Any other value MUST stop startup.

#### Scenario: Workspace scope shares cached prefixes across tenants
- **GIVEN** `PROMPT_CACHE_SCOPE=workspace`, tenants `a` and `b`, and a system prompt whose prefix measures 600 tokens
- **WHEN** `a` sends a request with that system prompt, and `b` sends one a minute later
- **THEN** `a`'s row has cache-write tokens 600
- **AND** `b`'s row has cached-prefix tokens 600

#### Scenario: Tenant scope keeps cached prefixes apart
- **GIVEN** `PROMPT_CACHE_SCOPE=tenant`, tenants `a` and `b`, and a system prompt whose prefix measures 600 tokens
- **WHEN** `a` sends a request with that system prompt, `b` sends one a minute later, and `b` sends another a minute after that
- **THEN** `a`'s row and `b`'s first row both have cache-write tokens 600
- **AND** `b`'s second row has cached-prefix tokens 600
- **AND** the provider received exactly one prefix-only call

#### Scenario: Unknown prompt-cache scope is rejected
- **GIVEN** `PROMPT_CACHE_SCOPE=org`
- **WHEN** the gateway app starts
- **THEN** startup fails with an error naming `PROMPT_CACHE_SCOPE` and the allowed values `workspace` and `tenant`

### Requirement: Exact prefix token counts
The token count of a stable prefix SHALL be the provider's exact count for that prefix sent alone, measured once
per model and prefix hash and then reused; it MUST NOT be estimated from characters. The counting call MUST pass
the spend guard, and MUST NOT get a log row of its own. A stable prefix without messages (tools only) MUST NOT be
counted: the request is served uncached, without a warning or a failure count.

#### Scenario: A prefix without messages is not counted
- **GIVEN** tenant `dev` and a request with tools and a user message, but no leading system or developer message
- **WHEN** `dev` sends it
- **THEN** the provider received no prefix-only call
- **AND** its log row has the prefix hash, cached-prefix tokens 0 and cache-write tokens 0
- **AND** no WARNING entry is logged and `prompt_cache_projection_failures_total` stays 0

#### Scenario: Prefix tokens are counted once per prefix
- **GIVEN** tenant `dev` and a system prompt never seen before
- **WHEN** `dev` sends three requests with that system prompt
- **THEN** the provider received exactly one prefix-only call, holding only the stable prefix
- **AND** the request log has exactly three rows, one per request

#### Scenario: A failed prefix count leaves the request uncached
- **GIVEN** tenant `dev`, a system prompt never seen before, and a provider whose prefix-only call fails with an upstream error
- **WHEN** `dev` sends a request with that system prompt
- **THEN** the response status is 200
- **AND** its log row has the prefix hash, cached-prefix tokens 0 and cache-write tokens 0
- **AND** a WARNING entry is logged with the request id
- **AND** `prompt_cache_projection_failures_total` increases by 1
- **AND** the next request with that system prompt tries the count again

### Requirement: Prompt-cache failures never fail a request
If the projected cache's state cannot be read or written within `PROMPT_CACHE_TIMEOUT_S`, the gateway SHALL serve
the request as it would otherwise. The row MUST hold the prefix hash with cached-prefix and cache-write tokens of
0, a WARNING MUST be logged with the request id, and `prompt_cache_projection_failures_total` MUST increase by 1.
A failure to mark an entry readable leaves that request's row unchanged.

#### Scenario: Unreachable prompt-cache store leaves the request uncached
- **GIVEN** tenant `dev`, `PROMPT_CACHE_TIMEOUT_S=0.2` and a prompt-cache store that never answers
- **WHEN** `dev` sends a request with a system prompt
- **THEN** the response status is 200 and arrives within 1 second
- **AND** its log row has the prefix hash, cached-prefix tokens 0 and cache-write tokens 0
- **AND** a WARNING entry is logged with the request id
- **AND** `prompt_cache_projection_failures_total` increases by 1

### Requirement: Prompt-cache benchmark
A benchmark script SHALL send a number of streaming requests (50 by default) that share one stable prefix of at
least 512 tokens through a running gateway. It then MUST print the cache writes and reads, the projected cost with
and without prompt caching and the saving, and time to first token for the first request and for the repeats
(median and p95), labelled "projected cost at Claude list prices".

#### Scenario: Benchmark prints projected saving and time to first token
- **GIVEN** a gateway with a provider that streams answers, and a shared system prompt that measures at least 512 tokens
- **WHEN** the benchmark runs with 5 requests
- **THEN** it reports 5 requests, 1 cache write and 4 cache reads
- **AND** it prints the projected cost with and without prompt caching, the saving in USD and percent, and time to first token for the first request and the median and p95 of the other 4
- **AND** every cost it prints is labelled "projected cost at Claude list prices"

### Requirement: Benchmark tenant
The benchmark SHALL run only as its own tenant (`BENCH_TENANT`, default `bench`), so its rows never appear in
another tenant's usage. It MUST stop before sending any request if its key is not an active key of that tenant.

#### Scenario: Benchmark refuses a key of another tenant
- **GIVEN** a key that belongs to tenant `dev`
- **WHEN** the benchmark is started with that key
- **THEN** it stops before sending any request, with an error naming tenant `dev` and the expected tenant `bench`
