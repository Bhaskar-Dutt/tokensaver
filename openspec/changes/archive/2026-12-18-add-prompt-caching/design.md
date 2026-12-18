# Design: add-prompt-caching

## Context

See proposal.md (Why). Current state that shapes the approach:

- **Prompts.** The gateway forwards the client's messages unchanged, apart from the model and the output cap
  (`prepare` in `gateway/proxy.py`). It adds nothing of its own yet.
- **Cached tokens today.** `with_usage` in `accounting/recorder.py` copies Ollama's
  `prompt_tokens_details.cached_tokens` into `cached_input_tokens`. Checked against Ollama 0.40.22 on 2026-12-17
  with a 617-token system prompt:
  - a repeat reported 621 of 632 prompt tokens as cached;
  - time to first token was 6.0 s cold and 0.12 s warm.

  That count reflects Ollama's in-memory cache, not Claude's billing.
- **Tokenizing.** Ollama 0.40.22 has no tokenize endpoint (`/api/tokenize` returns 404). Its OpenAI-compatible
  endpoint honours `keep_alive`: a request with `keep_alive: 30m` set the model's expiry 30 minutes ahead.
- **Redis.** Redis 7.4.7 (`make up`) is used only by `/healthz` today.
- **Claude's caching rules** (bundled Claude API reference, prompt caching; the minimum and prices confirmed by
  the reviewer on the live docs on 2026-12-18):
  - the cache lifetime is 5 minutes, or 1 hour, measured from the start of the request that writes or reads the
    entry, and a read restarts it;
  - an entry is available to other requests once the writing request's response begins;
  - writes cost 1.25× input (2× for 1 hour). Reads cost 0.05× input on Sonnet 5.5 and 0.1× on Haiku 5.5.
    `config/prices.yaml` already holds exactly these values;
  - the minimum cacheable prefix is 512 tokens for Sonnet 5.5 and Haiku 5.5;
  - caches are per model, and isolated per organization and per workspace.

## Goals / Non-Goals

**Goals:**
- One place decides the stable prefix and its hash, for this change and every later one that adds prompt content.
- A deterministic projection of Claude's cache, testable with a mocked provider and an in-memory store.
- No request ever fails or waits long because of the projection.

**Non-Goals:**
- Making Ollama's own cache hit more often. Keeping the model loaded helps, but the projection does not depend on
  it.
- Projecting the cache for anything except the stable prefix (see proposal: Out of scope).

## Decisions

### 1. Package layout

New package `src/tokensaver/prompting/`:

- `layout.py`: builds the provider messages and the stable prefix from a request and an optional context block.
- `prefix.py`: the canonical form of a stable prefix and its SHA-256 hash.
- `cache.py`:
  - the `PromptCacheStore` protocol and `RedisPromptCacheStore`;
  - `PromptCacheProjector`, which turns a stable prefix into a `CacheProjection`: prefix hash, cached-prefix
    tokens and cache-write tokens.

Accounting stays in `accounting/`. It receives a `CacheProjection` and never computes one.

### 2. Stable prefix: what it is and how it is hashed

- **What it is:**
  - the request's `tools`;
  - then the leading run of `system` and `developer` messages;
  - then the context block, sent as one `system` message placed right after that run.

  Claude renders tools before the system prompt, so tools belong in the prefix.
- **Not reordered.** A system message later in the conversation stays where it is and belongs to the variable
  part. Moving it would change what the model sees.
- **Canonical form:** `{"tools": [...], "messages": [...]}`, serialised as JSON with sorted keys, no extra
  whitespace and UTF-8. Every message field counts (role, content, name, ...), and list content is kept in order.
  The hash is SHA-256 hex (64 characters).
- **Not in the hash:** the model. The cache key adds the stand-in model (decision 3), so the hash identifies the
  prompt, not the model.
- **No prefix.** No tools and no leading system message means no prefix, no hash and no projection.

Alternative considered: also caching the conversation history, as Claude's automatic caching does. Rejected for
now: it needs per-conversation state, and a prefix-only projection is the conservative number (proposal: Out of
scope).

### 3. Projected cache entries in Redis: look up at the start, mark at the first response

- **Key:** `tokensaver:prompt-cache:entry:<scope>:<stand-in model>:<prefix hash>`. `<scope>` is `workspace`, or
  `tenant:<tenant id>` when `PROMPT_CACHE_SCOPE=tenant` (decision 3a). Only the hash is stored; no prompt text goes
  into Redis.
- **Lookup when the request starts:** `SET key 1 XX PX <remaining> GET`, with `<remaining>` as for the mark below.
  `XX` changes only an entry that already exists. The lookup runs before the prefix count (decision 4), so a
  count that takes seconds cannot let an entry expire that was readable when the request started. A prefix below
  the minimum is never marked, so its lookup finds nothing and changes nothing. (Before verify, the lookup ran after
  the count and passed the full TTL.)
  - A value back means **read**: the entry was readable, and its lifetime now restarts from this request's start.
  - Nothing back means **write**: nothing is stored yet.
- **Mark when the response starts:** a request projected as a write runs `SET key 1 NX PX <remaining>` when its
  non-streamed reply arrives, or when its stream's first chunk arrives. `<remaining>` is the request's start plus
  the TTL minus now, both read from the gateway's clock. (It was `PXAT <start + ttl>` before apply. The relative
  form gives the same expiry without depending on Redis's clock agreeing with the gateway's.)
  - From then on the entry is readable, and it lives `PROMPT_CACHE_TTL` from the start of the writing request.
  - `NX` keeps an entry that a later request has already read and refreshed.
  - If the response starts more than the TTL after the request started, nothing remains and nothing is stored,
    so the next request writes, as on Claude.
  - A stream that fails after its first chunk has still marked its entry: its response had started, so Claude
    would have written the cache.
- **Consequences:**
  - Requests that start before the first response, for example two simultaneous first requests, all miss the
    lookup and are all writes, as Claude bills them.
  - A request that fails before its response starts never marks, so the next request writes again.
- **Times** come from the gateway's injected clock (`Services.clock`). Tests move a fake clock and never sleep.
- **TTL:** `PROMPT_CACHE_TTL` is `5m` (300,000 ms) or `1h` (3,600,000 ms). The same setting picks `cache_write` or
  `cache_write_1h`.
- **Minimum size.** A prefix shorter than the stand-in's `min_cache_tokens` skips Redis entirely: no lookup, no
  mark.
- **Tools only.** A stable prefix with tools but no messages cannot be counted, because the provider needs at least
  one message. The request is served uncached with its hash. This is expected, so there is no WARNING and no
  failure count.

Alternatives considered:
- One `SET key 1 PX <ttl> GET` at the start (the first draft of this design): one round trip, but it makes the
  entry readable before any response exists. A second simultaneous first request would then be projected as a
  read, where Claude bills two writes.
- A Lua script: atomic, but unnecessary, because the lookup and the mark are each a single atomic command.
- A dict in the process: lost on restart, and not shared between workers.

### 3a. Cache scope

- Real Claude caches are isolated per organization and per workspace: requests in one workspace never read
  another's entries.
- `PROMPT_CACHE_SCOPE=workspace` (the default) models the gateway as one Claude workspace that serves every
  tenant, so tenants sending the same prefix share entries.
- `PROMPT_CACHE_SCOPE=tenant` models one workspace per tenant. The projected saving is lower whenever tenants
  share prompts.
- Prefix token counts (decision 4) are shared in both scopes. A count describes the prompt, not cache state.

Alternative considered: tenant scope as the default. It is more private, but it does not match how a single
gateway would call Claude, and only hashes are shared.

### 4. Exact prefix token counts

- **The count is the provider's own.** The count is the `prompt_tokens` of one non-streaming provider call with
  only the stable prefix (tools and prefix messages), `max_tokens=1` and the usual `keep_alive`. It includes the
  chat template's tokens for those messages and the assistant header, a few tokens. That is consistent with how
  the full request's `prompt_tokens` are counted.
- **Stored in Redis** under `tokensaver:prompt-cache:tokens:<model>:<prefix hash>`, with a 7-day expiry that
  restarts on each use. A client whose system prompt changes on every request then cannot grow Redis without
  limit.
- **Skipped when it cannot matter.** A Llama token covers at least one byte, so a prefix whose canonical form is
  shorter in UTF-8 bytes than `min_cache_tokens` cannot reach the minimum. It skips the count call and the
  projection.
- **The count call:**
  - it passes `ensure_spend_allowed` first;
  - it runs within the request's own deadline (decision 7);
  - it is never logged as a request: Claude would not make it.
- **First request.** It runs the count call before the real call. That call also loads the prefix into Ollama's
  own cache, so the real call reuses it and the total latency stays about the same as today's cold request.
- **On failure** (provider error or timeout), the request is served uncached, with a WARNING and the request id.
  Nothing is stored, so the next request tries again. A spend-guard refusal propagates: the request is refused like
  any other provider call, without a WARNING. If the lookup finds an entry but the prefix count then fails, the row
  is recorded as uncached (0/0, WARNING) while the entry's lifetime is still refreshed. This matches Claude, which
  would have read the cache, and keeps projected cost conservative.

Alternatives considered:
- Ollama `/api/tokenize`: not available in 0.40.22.
- A local Llama tokenizer: gated, and ruled out in CLAUDE.md's decisions.
- ceil(chars / 3.5): an estimate, and projected cost must use exact counts.
- Ollama's `cached_tokens` on the second request: it depends on what Ollama holds in memory, and the first
  request needs the count for its write.

### 5. Minimum cacheable size lives in the price file

Each model in `config/prices.yaml` gains `min_cache_tokens`, 512 for `claude-sonnet-5-5` and `claude-haiku-5-5`,
with a source comment. It is per-Claude-model billing data, like the rates, and changes with them. The loader
requires it for every model, and `ModelPrice` gains `cache_write`, `cache_write_1h` and `min_cache_tokens`.

### 6. Accounting

- **Record.** `UsageRecord` gains one field, `cache: CacheProjection | None`, holding the prefix hash and the
  projection's cached-prefix and cache-write tokens. The log row stores them as `prefix_hash`,
  `cached_input_tokens` and `cache_write_input_tokens`.
- **Applying the projection.** `with_usage` takes input and output from the provider and the cached and write
  counts from the projection, never from `prompt_tokens_details`. They are clamped: cached ≤ input and
  write ≤ input − cached. The clamp matters for estimated rows after a disconnect, whose input is
  ceil(chars / 3.5) of the messages.
- **Cost.** `projected_cost(price, input, cached, output, *, cache_write_input_tokens=0, ttl="5m",
  cache_hit=False)` returns
  (input − cached − write) × input + cached × cache_read + write × (cache_write or cache_write_1h) +
  output × output, per million tokens. A semantic-cache hit still costs 0.
- **Migration `0003_prompt_cache_columns`:**
  - adds `prefix_hash VARCHAR(64) NULL` and `cache_write_input_tokens INTEGER NOT NULL DEFAULT 0`;
  - replaces `cached_within_input` with `cache_within_input`, which checks cached + write ≤ input;
  - adds the write column to `tokens_not_negative`.

  Old rows get 0 and NULL, which is true for them.
- **Usage report.** `DailyUsage` and `GET /v1/usage` add `cache_write_input_tokens`, an additive change to the
  JSON.

### 7. Where it runs in a request, and one deadline

- **Order in the handler:**
  1. `prepare` the request;
  2. build the layout;
  3. project the cache (look up the entry, then count the prefix if needed);
  4. call the provider;
  5. when a request projected as a write gets its response started (reply received, or first stream chunk),
     mark the entry readable;
  6. record the usage with the projection attached.

  Both the non-streaming and streaming paths use the same projection. Stream accounting keeps it on
  `StreamAccounting`, so disconnects and midway failures record it too, clamped.
- **One deadline for the whole request.** The request deadline is computed once, at the start of the handler. The
  count call and the provider call share it, so a cold count cannot push the request past `REQUEST_TIMEOUT_S`.
  `complete()` and `stream_response()` take that deadline instead of starting their own.
- **Failures:**
  - **Redis.** Redis calls run inside `asyncio.timeout(PROMPT_CACHE_TIMEOUT_S)` (default 0.5 s, not shielded: a
    cancelled request needs no projection). A timeout or a Redis error during the lookup gives a
    projection with the hash, 0 cached and 0 write. A failure while marking leaves the request's own projection
    as it was, and the next request simply writes again.
  - **Counter.** Every failure (lookup, prefix count, mark) logs a WARNING with the request id and increments
    `prompt_cache_projection_failures_total`. The counter is held on `PromptCacheMetrics` in `Services`. Like
    `usage_write_timeouts_total`, it stays in-process until `add-observability` exports it.
  - **Spend guard.** A refused request never reaches the projection's count call with a paid provider, because
    that call passes the spend guard too and fails. So refused requests create no entries.

### 8. Ollama keep-alive

- `OllamaProvider` receives `keep_alive` from `OLLAMA_KEEP_ALIVE` and sets it in `extra_body` on every call,
  overwriting a client value.
- The setting accepts an integer number of seconds (`-1` means forever) or a Go-style duration such as `30m` or
  `1h30m`, the formats Ollama accepts. Anything else is rejected at startup with an error naming
  `OLLAMA_KEEP_ALIVE`.
- **Memory and latency on the 8 GB Mac:**
  - this change loads no new model, and the count call uses `LARGE_MODEL`;
  - keeping the 3B model (about 2 GB) loaded for 30 idle minutes avoids the 6 s cold start measured above;
  - `OLLAMA_MAX_LOADED_MODELS=1` still guarantees one model at a time, and `add-model-router` must expect a
    switch to evict it.

### 9. Wiring and test doubles

- **`create_app`** gains `prompt_cache_store`. When it, or the health checks, are not passed in, one Redis client
  is created and shared by both.
- **`Services`** gains `prompt_cache: PromptCacheProjector`.
- **Settings:**
  - `prompt_cache_ttl: Literal["5m", "1h"]`, with a validator message naming `PROMPT_CACHE_TTL`;
  - `prompt_cache_scope: Literal["workspace", "tenant"]`, with a validator message naming `PROMPT_CACHE_SCOPE`;
  - `prompt_cache_timeout_s > 0`;
  - `ollama_keep_alive`.
- **Test doubles in `tests/fakes.py`:**
  - `InMemoryPromptCacheStore(clock)`, whose minute-level scenarios move a fake clock;
  - `HangingPromptCacheStore`;
  - a `FakeProvider` step that holds its response on an `asyncio.Event` until the test releases it, so the
    simultaneous-requests scenario needs no sleeps;
  - `FakeProvider` learns to answer prefix-only calls with a scripted token count or error, and records them
    apart from real calls.
- **Real Redis.** `RedisPromptCacheStore` gets `db`-marked tests against the real Redis, using short TTLs in
  milliseconds.

### 10. Benchmark

- **Files:**
  - `scripts/bench_prompt_cache.py`, with `make bench-prompt-cache`;
  - `scripts/bench_prompt_cache_inputs/system_prompt.md`: a synthetic support policy, at least 512 tokens, written for
    the benchmark;
  - `scripts/bench_prompt_cache_inputs/questions.txt`: synthetic questions, cycled. No dataset or test split is read.
- **Each request:**
  - it goes through the running gateway with the `openai` client (`TOKENSAVER_BASE_URL`,
    `TOKENSAVER_API_KEY`), streaming with `max_tokens=32` to keep 50 requests to about 2 minutes on the M2;
  - it measures time to first token as the time to the first content chunk, on the client;
  - it collects the `X-Request-ID`.
- **Afterwards** it reads those rows from PostgreSQL (`DATABASE_URL`) and computes:
  - cost with caching: the sum of `projected_cost_usd`;
  - cost without caching: the same rows re-priced with cached and write set to 0, using `PriceTable`;
  - the saving, and the time to first token of the first request and the median and p95 of the rest.
- **Testable core.** The core, `run_benchmark(send, fetch_rows, ...)`, takes the send and fetch functions, so the
  scenario test runs it against the in-process gateway and the in-memory usage store.
- **Its own tenant.** Before sending anything, the script looks up the key's tenant (by its hash, as the gateway
  does) and stops unless it is `BENCH_TENANT` (default `bench`). Benchmark rows then never mix with a real tenant's
  usage report. Keys are stored only as hashes, so the script cannot fetch or create one for itself: the tenant is
  created once with `uv run tokensaver tenants create bench`.

## Risks / Trade-offs

- [A request projected as a write makes a second Redis call when its response starts] → This happens only on
  first use and after expiry. The call is bounded by `PROMPT_CACHE_TIMEOUT_S`, and a failure only means the next
  request writes again (counted).
- [A read refreshes an entry even if that request later fails] → Claude would also have read the cache by then,
  since the read happens when the request starts. The failed row itself records 0 tokens.
- [Llama token counts priced as Claude tokens] → This is the project-wide basis of "projected at Claude list
  prices", unchanged.
- [The count includes a few template tokens] → Consistent with the full request's `prompt_tokens`. The clamp
  keeps cached + write ≤ input.
- [A client that changes its system prompt per request pays one count call per request] → The byte-length check
  skips short prefixes. Long per-request prefixes would not be cached by Claude either, and count keys expire
  after 7 days.
- [The 512-token minimum may change] → It lives in `config/prices.yaml`, next to the rates, with its source.
- [Rows change meaning at migration 0003] → Old rows keep their values (`cache_write_input_tokens` 0). The README
  notes the date from which cached counts follow Claude's rules.

## Migration Plan

1. `make db-migrate` applies 0003. Rollback: `uv run alembic downgrade 0002` drops the two columns and restores
   the old constraint.
2. Add `PROMPT_CACHE_TTL`, `PROMPT_CACHE_SCOPE`, `PROMPT_CACHE_TIMEOUT_S` and `OLLAMA_KEEP_ALIVE` to
   `.env.example`. All are optional.
3. The Redis keys need no migration. Entries expire on their own; `redis-cli --scan --pattern
   'tokensaver:prompt-cache:*'` lists them.

## Open Questions

- None. The 512-token minimum and the cache price ratios were confirmed by the reviewer on the live Claude docs on
  2026-12-18.
