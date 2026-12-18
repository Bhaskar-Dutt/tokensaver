# Tasks

## 1. Settings and price table

- [x] 1.1 Record the reviewer's check in the `config/prices.yaml` header comment: the 512-token minimum for
  `claude-sonnet-5-5` and `claude-haiku-5-5` was confirmed on the live Claude prompt-caching docs on 2026-12-18.
  Add a test in `tests/test_prices.py` asserting, for both models:
  - `cache_write` = 1.25 × input and `cache_write_1h` = 2 × input;
  - `cache_read` = 0.05 × input for Sonnet 5.5 and 0.1 × input for Haiku 5.5.

  The current values already satisfy it. Check that the test passes.
- [x] 1.2 Add `min_cache_tokens` to both models in `config/prices.yaml`.
  - Make `ModelPrice` carry `cache_write`, `cache_write_1h` and `min_cache_tokens`, and require all three in the
    loader.
  - Check with `tests/test_prices.py`: a model missing any of them raises `PriceTableError`, and that test passes.
- [x] 1.3 Add these settings. Startup errors must name the variable.
  - `PROMPT_CACHE_TTL`: `5m` | `1h`, default `5m`;
  - `PROMPT_CACHE_SCOPE`: `workspace` | `tenant`, default `workspace`;
  - `PROMPT_CACHE_TIMEOUT_S`: > 0, default 0.5.

  Add `test_unknown_prompt_cache_ttl_is_rejected` and `test_unknown_prompt_cache_scope_is_rejected`, and check
  that they pass.

## 2. Accounting: cache-write tokens and prefix hash

- [x] 2.1 Add migration `0003_prompt_cache_columns`:
  - add `prefix_hash VARCHAR(64) NULL` and `cache_write_input_tokens INTEGER NOT NULL DEFAULT 0`;
  - replace `cached_within_input` with `cache_within_input` (cached + write ≤ input);
  - extend `tokens_not_negative` to the new column.

  Check: `make db-migrate`, `uv run alembic downgrade 0002` and `make db-migrate` again all succeed.
- [x] 2.2 Add `prefix_hash` and `cache_write_input_tokens` to `UsageRecord`, `UsageRow` and the ORM model.
  - `with_usage` takes the cached and write counts from a `CacheProjection` (default: none, so 0/0), never from
    `prompt_tokens_details`, and clamps them to fit within input tokens.
  - Extend `projected_cost` with the write term priced by `PROMPT_CACHE_TTL`.
  - Add these tests, and check they pass:
    - `test_cache_write_tokens_are_priced_at_the_cache_write_rate_for_the_ttl`;
    - `test_the_providers_cached_token_report_is_not_used_for_cost`.
  - Update these existing tests for the new fields:
    - `test_non_streamed_request_logs_a_complete_row`;
    - `test_projected_cost_from_the_price_table`;
    - `test_a_listed_claude_model_is_priced_as_itself`;
    - `test_unauthenticated_request_is_not_logged`.
- [x] 2.3 Store and read the new columns in `PostgresUsageStore`. Add `cache_write_input_tokens` to `DailyUsage`
  and to the `GET /v1/usage` JSON.
  - Add `test_cache_write_tokens_are_reported_per_day` (db).
  - Update `test_daily_totals_for_the_calling_tenant`, `test_days_without_requests_are_reported_as_zeros` and
    `test_rows_are_grouped_by_utc_day` for the new field.
  - Check that `make test` passes.
- [x] 2.4 Update the README request log table and `/v1/usage` example with `prefix_hash` and
  `cache_write_input_tokens`. Note that rows from before migration 0003 hold Ollama's cached-token counts. Check
  that the README example matches the JSON returned in 2.3's test.

## 3. Prompt layout and prefix hash (`src/tokensaver/prompting/`)

- [x] 3.1 Create `prompting/layout.py`. It builds the provider messages and the stable prefix:
  - the prefix is the tools, then the leading system and developer messages, then the optional context block as one
    `system` message;
  - no client message is moved.

  Add `test_context_block_is_placed_between_the_system_prompt_and_the_conversation` and
  `test_client_messages_are_never_reordered`, and check that they pass.
- [x] 3.2 Create `prompting/prefix.py` with the canonical JSON form and its SHA-256 hash (design decision 2). A
  request with no tools and no leading system message has no prefix. Add these tests, and check they pass:
  - `test_a_changed_prefix_gets_a_new_prefix_hash`, which covers one changed character, a changed tool and a changed
    context block;
  - `test_a_request_without_a_stable_prefix_has_no_prefix_hash`.

## 4. Projected cache and prefix counts

- [x] 4.1 Create `prompting/cache.py`:
  - the `PromptCacheStore` protocol;
  - `RedisPromptCacheStore` (design decisions 3, 3a and 4):
    - lookup with `SET key 1 XX PX <remaining> GET`, the TTL left from the request's start;
    - mark with `SET key 1 NX PX <start + ttl - now>` (design decision 3);
    - the scope in the entry key;
    - 7-day count keys shared by every scope.

  In `tests/fakes.py`, add `InMemoryPromptCacheStore(clock)`, with the same lookup and mark semantics, and
  `HangingPromptCacheStore`. Add db-marked tests against the real Redis, using millisecond TTLs, and check that
  they pass. They cover:
  - a lookup before any mark misses;
  - a mark then a lookup hits;
  - a mark with a time already past stores nothing;
  - `NX` keeps a refreshed entry;
  - count storage.
- [x] 4.2 Implement `PromptCacheProjector`:
  - the byte-length and `min_cache_tokens` checks;
  - the prefix count call (`max_tokens=1`, non-stream, spend guard first);
  - lookup at the start and a `mark_readable()` for later, all within `PROMPT_CACHE_TIMEOUT_S`;
  - a WARNING with the request id and `prompt_cache_projection_failures_total` += 1 on every failure (lookup,
    count, mark), the counter held on `PromptCacheMetrics` in `Services`.

  Teach `FakeProvider` to answer prefix-only calls with scripted counts or errors, and to record them apart from
  real calls. Add these tests, and check they pass:
  - `test_a_prefix_below_the_minimum_is_never_cached`;
  - `test_prefix_tokens_are_counted_once_per_prefix`;
  - `test_a_failed_prefix_count_leaves_the_request_uncached`, which also checks the counter;
  - `test_workspace_scope_shares_cached_prefixes_across_tenants`;
  - `test_tenant_scope_keeps_cached_prefixes_apart`.

## 5. Proxy wiring

- [x] 5.1 Compute the request deadline once in the handler.
  - Pass it to the projector, `complete()` and `stream_response()`, so the count call and the provider call share
    `REQUEST_TIMEOUT_S`.
  - Keep the projection on `UsageRecord` and on `StreamAccounting`.
  - Mark a write's entry readable when its response starts: in `complete()` once the reply arrives, and in the
    stream path once the first chunk arrives, before it is forwarded. Never mark it on a failure before that.

  Check: `test_request_timeout_returns_504` and `test_timeout_during_a_stream_ends_it_with_an_error_event` still pass, plus a new test where a slow prefix count and a slow reply together still end in 504 at `REQUEST_TIMEOUT_S`.
- [x] 5.2 Wire it into the app:
  - `create_app(prompt_cache_store=...)` creates one Redis client, shared with the health check, when the store or
    the checks are not passed in;
  - `Services.prompt_cache`;
  - `tests/fakes.running_gateway` passes the in-memory store.

  Check that `make test` passes with no Redis calls from unit tests.
- [x] 5.3 Add these tests through the gateway, and check they pass. Time is moved with the fake clock passed to
  `running_gateway` and `InMemoryPromptCacheStore`, never with real sleeps. Concurrency uses a `FakeProvider` step
  that holds its response on an `asyncio.Event`.
  - `test_two_requests_with_the_same_prefix_report_the_same_prefix_hash_and_cached_prefix_tokens_on_the_second`;
  - `test_projected_cost_uses_cache_read_for_cached_prefix_tokens`;
  - `test_cache_entry_expires_after_ttl_from_request_start`: written by a request starting at t0, a request
    starting at t0 + TTL + 1 s is projected as a write;
  - `test_cache_read_refreshes_ttl`: read at t0 + 4 min with a 5 min TTL, a request at t0 + 8 min is still a read;
  - `test_two_simultaneous_first_requests_are_both_projected_as_cache_writes`;
  - `test_a_failed_request_does_not_make_its_prefix_cached`;
  - `test_stream_failing_after_first_chunk_still_marks_prefix`: the response had started, so Claude would have
    written the cache, and the next request is a read;
  - `test_unreachable_prompt_cache_store_leaves_the_request_uncached`, which uses `HangingPromptCacheStore`,
    expects a response within 1 s and checks the counter;
  - a streaming test showing that an interrupted stream's estimated row keeps the projection, clamped.
- [x] 5.4 Add a "Prompt caching" section to the README. It covers:
  - the stable-prefix rule for clients (put fixed instructions first);
  - what is projected, and the write and read pricing at the `PROMPT_CACHE_TTL` rate;
  - when an entry becomes readable (once the first response starts), so simultaneous first requests are all
    writes;
  - `PROMPT_CACHE_SCOPE`, noting that real Claude caches are isolated per organization and per workspace;
  - the `prompt_cache_projection_failures_total` counter next to `usage_write_timeouts_total`;
  - the 512-token minimum;
  - the extra prefix count call on a new prefix;
  - the label "projected cost at Claude list prices".

  Check that the section's numbers match the spec's worked example.

## 6. Ollama keep-alive

- [x] 6.1 Add the `OLLAMA_KEEP_ALIVE` setting (default `30m`). Accept integer seconds or Go-style durations;
  anything else is a startup error naming the variable. Add `test_invalid_keep_alive_is_rejected_at_startup` and
  check that it passes.
- [x] 6.2 Make `OllamaProvider` set `keep_alive` in `extra_body` on every chat, stream and prefix count call,
  overwriting a client value. Add these tests, and check they pass:
  - `test_ollama_calls_keep_the_model_loaded`;
  - `test_client_keep_alive_is_replaced_by_the_gateway_setting`.

  Also extend the ollama-marked test to check `/api/ps` shows an expiry about `OLLAMA_KEEP_ALIVE` ahead, and check
  that `make test-ollama` passes.

## 7. Benchmark

- [x] 7.1 Add the benchmark inputs:
  - `scripts/bench_prompt_cache_inputs/system_prompt.md`: a synthetic support policy of at least 512 tokens;
  - `scripts/bench_prompt_cache_inputs/questions.txt`: synthetic questions.

  Nothing may be read from `data/`. Check: one prefix count call through the running gateway reports at least 512
  prompt tokens.
- [x] 7.2 Add `scripts/bench_prompt_cache.py`:
  - `run_benchmark(send, fetch_rows, n=50)`: streaming requests with `max_tokens=32`, client-side time to first
    token, collecting `X-Request-ID`;
  - read the rows from PostgreSQL;
  - print the projected cost with and without caching, the saving, and the time to first token (first, median,
    p95), all labelled "projected cost at Claude list prices";
  - add `make bench-prompt-cache`.

  Add `test_benchmark_prints_projected_saving_and_time_to_first_token` against the in-process gateway, and check
  that it passes.

## 8. Real-stack check

- [x] 8.1 Run the real stack: `make up`, `make db-migrate`, `make run`. Then send two requests with the dev tenant
  that share a long system prompt. Check in `request_log` that both rows have the same `prefix_hash`, the first
  has write tokens, the second has cached tokens, and the costs match the price table. Do not print the tenant
  key.
- [x] 8.2 Run `make bench-prompt-cache` with 50 requests, and record its printed saving and time to first token in
  the archive notes. Stop the server started for this.

## 9. Follow-ups after apply

- [x] 9.1 Skip the prefix count quietly for a stable prefix without messages (tools only): served uncached with
  its hash, no provider call, no WARNING, no failure count. Add `test_a_prefix_without_messages_is_not_counted`,
  check that it passes, and check that removing the check makes it fail.
- [x] 9.2 Make the benchmark run only as its own tenant (`BENCH_TENANT`, default `bench`), refusing any other key
  before sending. Add `test_benchmark_refuses_a_key_of_another_tenant` and check that it passes. Document it in
  README, CLAUDE.md and `.env.example`.
- [x] 9.3 Delete the 52 rows that tasks 8.1 and 8.2 wrote under the dev tenant, after the reviewer has approved
  the exact DELETE statement. Check that the dev tenant's other rows are unchanged.

## 10. Done

- [x] 10.1 Tests pass (`make test`), and every one of the 35 scenarios in this change's delta specs has a test of
  the same name.
- [x] 10.2 `make lint` passes (ruff, format check, and mypy on `src`, `tests` and `scripts`).
- [x] 10.3 The evals for this change pass. No eval suite exists until `add-eval-harness`. Every scenario here is
  covered by pytest, and the benchmark in 8.2 measures the saving, so this is satisfied by 10.1 and 8.2. Record
  that in the archive notes.
- [x] 10.4 Docs updated:
  - `README.md`: prompt caching, request log columns, `/v1/usage` field, keep-alive;
  - `CLAUDE.md`: add `make bench-prompt-cache` to Commands;
  - `.env.example`: `PROMPT_CACHE_TTL`, `PROMPT_CACHE_SCOPE`, `PROMPT_CACHE_TIMEOUT_S`, `OLLAMA_KEEP_ALIVE`.

## Workflow follow-up

- Human review of the proposal, then `/opsx:apply`, `/opsx:verify`, `/opsx:archive`.
- `add-okf-knowledge-bundle` and `add-grounded-answers` fill the context-block slot. `add-model-router` must expect
  a model switch to evict the loaded model despite `keep_alive`.

## Archive notes

- Real-stack check (8.1), 2026-12-18, `llama3.2:3b` on the M2. Two requests sharing the benchmark's system prompt
  had the same `prefix_hash`:
  - the first wrote 678 tokens, at a projected cost of $0.001837;
  - the second read them, at a projected cost of $0.0002198;
  - both match the price table. The exact prefix count of 678 tokens confirms 7.1 (at least 512).

  Redis held the cache entry, its lifetime restarted by the read, and the 7-day token count. `/api/ps` showed the
  model loaded until 30 minutes after the last call.
- Benchmark (8.2), `make bench-prompt-cache`, 50 streaming requests: 1 cache write, 49 cache reads.
  - Projected cost with prompt caching: $0.019847. Without: $0.082630. Saving: $0.062783 (76.0%). All are
    projected costs at Claude list prices.
  - Time to first token: 0.696 s for the first request (this includes the prefix count call; the model was
    already loaded), and median 0.120 s, p95 0.142 s for the other 49.
- Evals (10.3): no eval suite exists until `add-eval-harness`. All 35 scenarios in this change's delta specs are
  covered by pytest tests of the same name, and 8.2 measures the saving.
- Changed during apply:
  - The benchmark inputs moved to `scripts/bench_prompt_cache_inputs/`. A folder with the script's own name made
    mypy resolve `scripts.bench_prompt_cache` to the folder. `scripts/__init__.py` was added for the same reason.
  - Marking an entry readable uses `SET … NX PX <remaining>` instead of `PXAT` (design decision 3).
- Follow-ups after apply (group 9), 2026-12-18:
  - 9.1: a stable prefix of tools alone is not counted; the request is served uncached with its hash, with no
    provider call, no WARNING and no failure count.
  - 9.2: the benchmark runs only as its own tenant (`BENCH_TENANT`, default `bench`) and refuses any other key
    before sending.
  - 9.3: 8.1 and 8.2 were measured as tenant `dev`, before 9.2. Their 52 rows (prefix hash `c74e1f6d…`) were
    deleted on 2026-12-18 with a count-checked DELETE; the dev tenant's 3 earlier rows remain.
- Changed after verify:
  - The lookup now runs before the prefix count and refreshes the entry to `PROMPT_CACHE_TTL` from the request's
    start (`PX <remaining>`), so a slow count cannot turn a read into a write (design decision 3,
    `test_a_slow_prefix_count_reads_the_entry_as_it_was_at_request_start`).
  - Design decisions 4, 6, 7 and 9 now match the code (spend-guard refusals, `UsageRecord.cache`,
    `projected_cost`'s keyword arguments, `asyncio.timeout`, `asyncio.Event`).
