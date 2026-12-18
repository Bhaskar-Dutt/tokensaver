# Proposal: add-prompt-caching

## Why

A customer-support bot sends the same long system prompt with every question, and Claude bills a repeated prefix
at the cache-read price, 0.05× of the input price on Sonnet 5.5. Today the gateway neither keeps prompts in a
cache-friendly shape nor projects what Claude would bill for a repeated prefix. The request log stores whatever
cached-token count Ollama reports. That count reflects Ollama's own in-memory cache, not Claude's billing rules
(5-minute lifetime, 512-token minimum, a 1.25× write premium), so the projected saving cannot be trusted. Prompt
caching is the cheapest saving on the roadmap, and every later change (RAG, routing, budgets) builds prompts on
top of the layout defined here.

## What Changes

- **Stable prefix layout.** Every prompt is split into a stable prefix followed by the variable part. The stable
  prefix is, in this order:
  1. the request's tool definitions;
  2. the leading system and developer messages;
  3. a gateway-supplied context block, when there is one. The OKF context block arrives in
     `add-grounded-answers`; this change only reserves its slot.

  Content the gateway adds per request must go after the prefix, never inside it. The gateway does not reorder
  the client's messages.
- **Prefix hash.** A SHA-256 over a canonical form of the stable prefix identifies it. It is stored on the log
  row. A request with no system message and no tools has no prefix and no hash.
- **Projected Claude prompt cache, kept in Redis.** For each stand-in model, prefix hash and cache scope, the
  gateway applies Claude's caching rules:
  - a request whose prefix has no readable entry writes it to the cache;
  - an entry becomes readable only once the writing request's response starts (a non-streamed reply arrives, or
    a stream's first chunk). Requests that start before then, such as two simultaneous first requests, are all
    writes, as Claude bills them. A request that fails before its response starts leaves nothing cached;
  - a request that starts within `PROMPT_CACHE_TTL` (5 minutes by default, or 1 hour) of the start of the
    request that wrote or last read the entry reads it, and every read restarts the timer;
  - a prefix shorter than the stand-in model's minimum (512 tokens for Sonnet 5.5 and Haiku 5.5, confirmed on
    the Claude docs on 2026-12-18) is never cached.

  Whether a request reads or writes is decided when it starts, as Claude measures cache lifetime from the start
  of a request.
- **Cache scope.** Real Claude caches are isolated per organization and per workspace: one workspace never reads
  another's entries. `PROMPT_CACHE_SCOPE=workspace` (the default) models every tenant sending through one gateway
  workspace, so tenants with the same prefix share entries. `PROMPT_CACHE_SCOPE=tenant` models one workspace per
  tenant.
- **Failures are counted.** Every prompt-cache failure (store lookup, prefix count, marking an entry readable)
  logs a WARNING and increments the in-process counter `prompt_cache_projection_failures_total`, next to the
  existing `usage_write_timeouts_total`.
- **Exact prefix token counts.** Ollama has no tokenize endpoint. So the first time a prefix is seen, the gateway
  counts its tokens with one prefix-only call (`max_tokens=1`) and stores the count in Redis. That call also
  warms Ollama's own cache for the real request.
- **Accounting (BREAKING for the request log's meaning).**
  - Cached-prefix tokens now come from the projected cache, not from Ollama's report.
  - A new cache-write token count is stored on each row.
  - Projected cost becomes uncached input × input rate + cached-prefix × `cache_read` + cache-write ×
    `cache_write` (or `cache_write_1h` when `PROMPT_CACHE_TTL=1h`) + output × output rate.
  - New log columns: `prefix_hash` and `cache_write_input_tokens`.
  - `GET /v1/usage` reports cache-write tokens per day and in the totals.
- **Ollama keeps the model loaded.** Every Ollama call sends `keep_alive` from `OLLAMA_KEEP_ALIVE` (default
  `30m`). A client-supplied `keep_alive` is replaced. This was checked against Ollama 0.40.22: its
  OpenAI-compatible endpoint honours `keep_alive`.
- **Prompt-cache benchmark.** `scripts/bench_prompt_cache.py` (`make bench-prompt-cache`) sends 50 streaming
  requests through the running gateway, all sharing one support system prompt of at least 512 tokens. It prints:
  - the cache writes and reads;
  - the projected cost with and without prompt caching, and the saving;
  - time to first token for the first request and for the repeats (median and p95).

## Capabilities

### New Capabilities
- `prompt-caching`: the stable-prefix layout, the prefix hash, the projected Claude prompt cache (writes, reads,
  when an entry becomes readable, lifetime, minimum size, scope), exact prefix token counts, failure handling,
  and the benchmark.

### Modified Capabilities
- `cost-accounting`:
  - "One log row per chat completion" gains the prefix hash and cache-write tokens.
  - "Projected cost from the price table" takes cached-prefix and cache-write tokens from the projected cache
    and prices writes at the cache-write rate.
- `usage-reporting`: "Daily usage report" adds cache-write tokens.
- `llm-providers`: adds the requirement "Ollama keeps the model loaded".

## Dependencies on earlier changes

- `add-proxy-baseline` (archived): the provider interface, the Ollama adapter and the spend guard's call sites.
- `add-cost-accounting` (archived): the request log, the price table, the recording path and `GET /v1/usage`.
  Its proposal named this change as the one that adds cache-write tokens.

Later changes that build on this one:
- `add-grounded-answers` fills the context-block slot.
- `add-model-router` brings a second stand-in model; the cache is already keyed by stand-in model.
- `add-tenant-budgets` reserves and settles with the cost formula defined here.
- `add-observability` exports time to first token and the cache hit rate.

## Out of scope

- The OKF context block's content and retrieval (`add-okf-knowledge-bundle`, `add-grounded-answers`). Here the
  slot is only exercised by unit tests.
- Caching conversation history. Claude can also cache earlier turns; this change projects only the stable
  prefix, which keeps the projected saving conservative.
- Two cache breakpoints (system prompt alone, and system prompt plus context block). There is one breakpoint, at
  the end of the stable prefix. Revisit in `add-grounded-answers`.
- Pre-warming or keep-alive requests that refresh the projected Claude cache. Only real requests refresh it.
- Time to first token in the request log or in metrics (`add-observability`). This change measures it only in
  the benchmark.
- Any change to what the client receives: response bodies, including `usage`, are unchanged.

## New env vars, dependencies and folders

- Env vars:
  - `PROMPT_CACHE_TTL`: optional, `5m` (default) or `1h`. Sets how long an entry lives and which write price
    applies.
  - `PROMPT_CACHE_SCOPE`: optional, `workspace` (default) or `tenant`. Whether tenants share projected cache
    entries.
  - `PROMPT_CACHE_TIMEOUT_S`: optional, default `0.5`. The longest the Redis cache lookup may take before the
    request goes ahead uncached.
  - `OLLAMA_KEEP_ALIVE`: optional, default `30m`. An Ollama duration such as `30m`, `1h` or `-1` (forever).
  - The benchmark reads `TOKENSAVER_BASE_URL` (default `http://localhost:8000/v1`), `TOKENSAVER_API_KEY`,
    `BENCH_TENANT` (default `bench`) and the existing `DATABASE_URL`. It runs only as its own tenant, so its rows
    never mix with real usage.
- Dependencies: none. Redis (`redis-py`) and `hashlib` are already available.
- Folders and files:
  - `src/tokensaver/prompting/`: the prompt layout, prefix hash, projected cache and prefix token counter.
  - `scripts/bench_prompt_cache.py`, with its system prompt and questions in `scripts/bench_prompt_cache_inputs/`.
  - `migrations/versions/0003_prompt_cache_columns.py`.
  - `config/prices.yaml` gains a `min_cache_tokens` field for each model.

## Impact

- **Code:**
  - `gateway/proxy.py`: projects the cache before each provider call and records the result.
  - `gateway/app.py`: a shared Redis client and the prompt-cache store.
  - `accounting/` (`prices.py`, `recorder.py`, `store.py`, `models.py`): cache-write tokens and their price.
  - `providers/ollama.py`: `keep_alive`.
  - `gateway/usage.py` and `settings.py`.
- **API:**
  - Chat completion responses are unchanged.
  - `GET /v1/usage` gains `cache_write_input_tokens` in each day and in `total`, an additive change.
- **Database:** two new columns on `request_log` and a check that cached plus cache-write tokens do not exceed
  input tokens. `make db-migrate` is required.
- **Redis:** two kinds of keys.
  - Projected cache entries expire after the TTL. Their keys include the scope (`workspace`, or the tenant).
  - Prefix token counts, one per prefix and model (a handful for a support bot), are shared by every scope and
    expire 7 days after their last use.
- **Latency:**
  - The first request with a new prefix pays one extra local prefix-only call; repeats pay nothing extra.
  - Every request adds one Redis round trip, capped by `PROMPT_CACHE_TIMEOUT_S`. A request projected as a write
    adds a second one when its response starts, to make the entry readable.
- **Memory (8 GB Mac):** with `OLLAMA_KEEP_ALIVE=30m` the 3B model (about 2 GB) stays resident for 30 minutes
  when idle. `OLLAMA_MAX_LOADED_MODELS=1` still evicts it when another model is needed.
- **Numbers:** projected costs of new rows change meaning, now following Claude's cache rules. Rows written
  before migration 0003 keep their old values.
