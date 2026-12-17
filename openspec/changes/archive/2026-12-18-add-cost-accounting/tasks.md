# Tasks: add-cost-accounting

## 1. Setup: dependencies and settings

- [x] 1.1 Declare the dependencies:
  - `pyyaml` and `anyio` under `[project.dependencies]`;
  - `types-PyYAML` in the dev group.

  Run `uv lock && uv sync`. Verify `uv run python -c "import yaml, anyio"` succeeds and `uv.lock` changed only for
  these entries.
- [x] 1.2 Add to `Settings`:
  - `price_profile: str` (required);
  - `prices_file: Path = Path("config/prices.yaml")`;
  - `usage_write_timeout_s: float = 2.0`, with the range validator from design decision 12: greater than 0 and at
    most 5, otherwise a clear error naming `USAGE_WRITE_TIMEOUT_S` and the range.

  Add `price_profile` to `make_settings` in `tests/fakes.py`.

  Test to add, which must pass: `test_write_timeout_outside_the_allowed_range_is_rejected`, covering 0 and 5.5
  (rejected) and 5 (accepted). Verify `make test` still passes.
- [x] 1.3 Document `PRICES_FILE` and `USAGE_WRITE_TIMEOUT_S` in `.env.example` next to `PRICE_PROFILE`. For the
  timeout, give the allowed range (0, 5] and the recommended 2 to 5 s. Verify
  `Settings(_env_file=".env.example")` loads without error.

## 2. Price table and projected cost (cost-accounting)

- [x] 2.1 Implement `src/tokensaver/accounting/prices.py` (design decisions 2 and 3):
  - `PriceTable.load(path, profile)` with `Decimal` rates;
  - `price_for(model)`: stand-in first, then the model itself, else `UnpricedModelError` naming the model and
    profile;
  - `projected_cost(price, input, cached, output, cache_hit)`.

  Tests to add, which must pass:
  - `test_projected_cost_from_the_price_table`
  - `test_a_listed_claude_model_is_priced_as_itself`
  - `test_cache_hit_costs_zero` (the cost part)
  - an unknown-profile unit test
- [x] 2.2 Load the price table in `create_app` and call `price_for(settings.large_model)` at startup. Tests to add,
  which must pass:
  - `test_local_model_without_a_stand_in_is_rejected`
  - `test_unknown_price_profile_is_rejected`

  Both use a temporary prices file or override, and check that the error names the model or profile.

## 3. Request log table and store (cost-accounting)

- [x] 3.1 Add `RequestLogRow` in `src/tokensaver/accounting/models.py` and migration
  `migrations/versions/0002_create_request_log.py`, with the columns, check constraints and the
  `(tenant_id, created_at)` index from design decision 4.

  Verify:
  - `make db-migrate` applies it;
  - `uv run alembic downgrade 0001 && make db-migrate` round-trips;
  - the session fixture migrates `tokensaver_test`.
- [x] 3.2 Implement the `UsageStore` protocol and `PostgresUsageStore` (`insert`, `daily`) in
  `src/tokensaver/accounting/store.py`, and add an `InMemoryUsageStore` (insert only, recording rows) to
  `tests/fakes.py`.

  Add `db`-marked tests, which must pass:
  - a row round-trips;
  - the database rejects a cache-hit row with a non-zero cost or a route that disagrees with `cache_hit`.
- [x] 3.3 Make the usage table idempotent per request id (design decision 6):
  - `request_id` is `UNIQUE` in `request_log`, in both the model and migration `0002`;
  - `PostgresUsageStore.insert` uses `INSERT ... ON CONFLICT (request_id) DO NOTHING` and returns whether it wrote
    a row;
  - `InMemoryUsageStore` keeps the first row for a request id in the same way and counts its insert calls.

  Add a `db`-marked test, which must pass: a second insert with the same request id returns false and leaves the
  first row unchanged.

## 4. Recording, request id and the non-streaming path (cost-accounting)

- [x] 4.1 Add the pure ASGI request-id middleware (design decision 5): a new `uuid4` per request, monotonic and
  UTC start times in `scope["state"]`, `X-Request-ID` on the response start, and the client header ignored.

  Tests to add, which must pass:
  - `test_response_request_id_matches_the_log_row`
  - `test_client_supplied_request_id_is_replaced`
- [x] 4.2 Implement `UsageRecord` and `record_usage` in `src/tokensaver/accounting/recorder.py` (design decision 6):
  - price the record;
  - insert inside a shielded scope with `move_on_after(usage_write_timeout_s)`;
  - log failures and timeouts with the request id and never the message text.

  Tests to add, which must pass:
  - `test_log_write_failure_does_not_fail_the_request`
  - `test_slow_log_write_is_abandoned_after_the_timeout`
  - `test_recording_an_unpriced_model_fails`
- [x] 4.3 Wire `Services` (`prices`, `usage`, `clock`, `metrics`) and the `create_app` parameters (`usage_store`,
  `clock`).
  Record every non-streaming request in the handler with status `ok`, `error` or `refused` (design decisions 6
  and 9).

  Tests to add, which must pass:
  - `test_non_streamed_request_logs_a_complete_row`, which also asserts that no column holds the message or
    completion text;
  - `test_unauthenticated_request_is_not_logged`
  - `test_provider_error_is_logged_with_zero_cost`
  - `test_cache_hit_costs_zero`: the row part, via `record_usage` with route `cache`.
- [x] 4.4 Put a timeout on the shielded write (design decision 6):
  - `record_usage` inserts inside one `anyio.move_on_after(usage_write_timeout_s, shield=True)` scope;
  - on timeout, log at ERROR level with the request id and the unsaved usage (tenant id, model, route, status,
    token counts, `usage_estimated`, projected cost) and never message text, and increment
    `usage_write_timeouts_total` on a `UsageMetrics` object held by `Services`;
  - log any other write failure with `log.exception`.

  Extend `test_slow_log_write_is_abandoned_after_the_timeout` to assert the ERROR record, its fields, and that the
  counter rises by 1. It must pass.

## 5. Streaming accounting (cost-accounting)

- [x] 5.1 Add `estimate_text_tokens(chars) = (2 * chars + 6) // 7` (design decision 8) with a unit test for 0, 7,
  35 and 70 characters.

  Implement `StreamAccounting`:
  - track usage, streamed characters, status and error type;
  - its `finish()` runs once, and uses exact or estimated counts.

  Update `_sse` to feed it, and to call `finish()` in its `finally` after closing the upstream stream.
- [x] 5.2 Add `AccountedStreamingResponse` (design decision 7). In a shielded `finally` it does two things:
  - closes the body iterator;
  - calls `finish()`.

  Record errors raised before the first chunk in the handler.

  Tests to add, which must pass:
  - `test_streamed_request_logs_correct_tokens_and_cost`
  - `test_streamed_usage_is_logged_when_the_client_did_not_ask_for_it`
  - `test_non_streamed_and_streamed_requests_produce_the_same_log_fields`
  - `test_disconnected_stream_logs_an_estimated_row`, parametrized over a raw ASGI 2.3 scope with
    `http.disconnect` and an ASGI 2.4 scope whose `send` raises `OSError`. Both cases must write exactly one row
    and close the provider stream.
  - `test_stream_failing_midway_logs_an_estimated_row`
  - `test_stream_timing_out_before_its_first_chunk_is_logged_with_zero_cost`

  Verify the existing `test_cancelled_stream_closes_the_provider_stream` still passes.
- [x] 5.3 Bound and de-duplicate the stream cleanup (design decision 7):
  - `AccountedStreamingResponse`'s `finally` runs inside `anyio.move_on_after(usage_write_timeout_s, shield=True)`;
  - `StreamAccounting.finish()` sets its done flag before any work.

  Tests to add, which must pass:
  - `test_slow_usage_write_after_a_disconnect_ends_the_request`, parametrized over a raw ASGI 2.3 scope with
    `http.disconnect` and an ASGI 2.4 scope whose `send` raises `OSError`. It asserts that the request ends within
    1 s of the disconnect, that an ERROR record carries the request id and the unsaved usage, and that
    `usage_write_timeouts_total` rose by 1.
  - `test_completed_stream_closed_by_the_client_is_recorded_once`: read a normal stream to `[DONE]`, then close it
    from the client side, so both the generator's cleanup and the subclass's close step run. It asserts exactly
    one row for the request id, holding the exact usage, and one write to the store.
- [x] 5.4 Add a short comment on `AccountedStreamingResponse` explaining the ASGI behaviour. With Starlette 1.10
  (pinned in `uv.lock`), ASGI before 2.4 cancels the stream's task group, so cleanup is shielded; ASGI 2.4 raises
  `OSError` from `send` and never closes the generator, so this class closes it.

  Verify that `uv lock --check` passes and that `uv.lock` still pins starlette 1.10.0, uvicorn 0.57.0 and anyio
  4.16.0. If any differ, re-check `starlette/responses.py` and uvicorn's `spec_version`, and update the comment and
  design decision 7.

## 6. Spend guard (llm-providers)

- [x] 6.1 Add `paid: ClassVar[bool] = False` to `Provider` and set `ClaudeProvider.paid = True`. Add
  `ensure_spend_allowed(provider, settings)` in `src/tokensaver/providers/guard.py` and call it:
  - before every `chat` attempt in `complete()`;
  - before every `stream` attempt in `_first_chunk()`, the retry included;
  - from `ClaudeProvider._refuse_if_disabled`.

  Add a `paid` option to `FakeProvider` in `tests/fakes.py`.

  Tests to add, which must pass:
  - `test_spend_guard_blocks_a_paid_call`, which also asserts the `refused` log row;
  - `test_spend_guard_blocks_a_paid_stream`
  - `test_local_provider_is_not_blocked_at_zero_spend`

  The existing `test_paid_provider_refuses_to_start_at_zero_spend` and
  `test_paid_provider_refuses_calls_at_zero_spend` must still pass.

## 7. Usage report (usage-reporting)

- [x] 7.1 Implement `GET /v1/usage` in `src/tokensaver/gateway/usage.py` (design decision 11):
  - `require_tenant`;
  - hand-parsed `tenant`, `from` and `to`, with OpenAI-style 400 and 403 errors;
  - defaults from `Services.clock`;
  - `PostgresUsageStore.daily` with UTC-day grouping;
  - every day filled in, totals, and the `cost_basis` and `currency` labels.

  `db`-marked tests to add, which must pass:
  - `test_daily_totals_for_the_calling_tenant`
  - `test_days_without_requests_are_reported_as_zeros`
  - `test_rows_are_grouped_by_utc_day`
  - `test_report_is_labelled_as_projected_even_when_empty`
  - `test_usage_of_another_tenant_is_forbidden`
  - `test_naming_the_calling_tenant_is_allowed`
  - `test_usage_without_an_api_key_is_rejected`
  - `test_default_range_is_the_current_month`
  - `test_invalid_date_range_is_rejected`
- [x] 7.2 Document the following in `README.md`:
  - `GET /v1/usage`: its parameters, defaults, response example and 400/403 errors;
  - the `X-Request-ID` header;
  - the request-log fields, including `usage_estimated`;
  - the spend guard.

  Every cost mention must be labelled "projected cost at Claude list prices". Verify the README's curl example
  for `/v1/usage` returns 200 against `make run`.

## 8. End-to-end check on the real stack

- [x] 8.1 Run `make up` and `make db-migrate`, then `make run`. With the dev tenant's key, send one non-streaming
  and one streaming request (`stream_options.include_usage` off) using the official `openai` client against
  `LARGE_MODEL`, and do the following:
  - interrupt a third, streamed request mid-way;
  - confirm in PostgreSQL that three rows exist, with exact usage on the first two and `usage_estimated=true` and
    status `cancelled` on the third;
  - confirm `GET /v1/usage` reports them under today's UTC date.

  Then stop only the server process started for this check. Verify `make test-ollama` still passes.

## 9. Verify follow-ups

From `/opsx:verify` on 2026-12-18.

- [x] 9.1 W1: an unexpected 500 carries `X-Request-ID` (design decision 5). The generic `Exception` handler adds
  it from `request.state`. Test to add, which must pass: `test_unexpected_server_error_carries_the_request_id`,
  with a provider that raises `RuntimeError`; the 500's id equals the `server_error` log row's request id.
- [x] 9.2 W2: `_sse` catches any other exception, logs it with `log.exception` and the request id, and ends the
  stream with a final `server_error` event (design decisions 7 and 9). Test to add, which must pass:
  `test_stream_failing_with_an_unexpected_error_logs_a_server_error_row`.
- [x] 9.3 S1: empty `/v1/usage` query values count as absent (design decision 11). `db`-marked test to add, which
  must pass: `test_empty_query_values_are_treated_as_absent`.
- [x] 9.4 S2: test to add, which must pass: `test_stream_timing_out_midway_logs_an_estimated_row` (status
  `error`, error type `timeout`, estimated usage).
- [x] 9.5 S3: keep the non-streaming estimate when the provider reports no usage, with `usage_estimated=true`
  (design decision 9's table). Test to add, which must pass:
  `test_non_streamed_answer_without_usage_logs_an_estimated_row`.
- [x] 9.6 S4: `AccountedStreamingResponse` catches `ClientDisconnect` (ASGI 2.4) and logs it at debug level
  (design decision 7). Test to add, which must pass: `test_client_disconnect_mid_stream_is_logged_at_debug_level`.

## 10. Done

- [x] 10.1 Tests pass (`make test`), and every one of the 34 scenarios in this change's delta specs has a test of
  the same name.
- [x] 10.2 `make lint` passes (ruff, format check, and mypy on `src` and `tests`).
- [x] 10.3 The evals for this change pass. No eval suite exists until `add-eval-harness`; every scenario here is
  covered by pytest, so this is satisfied by 9.1. Record that in the archive notes.
- [x] 10.4 Docs updated:
  - `README.md`: usage report, request id, request log, spend guard; every cost labelled "projected cost at Claude
    list prices";
  - `CLAUDE.md`: no change, unless a command was added;
  - `.env.example`: `PRICES_FILE`, `USAGE_WRITE_TIMEOUT_S`.

## Workflow follow-up

- Human review of the proposal, then `/opsx:apply`, `/opsx:verify`, `/opsx:archive`.
- `add-prompt-caching` extends `request_log` and the cost formula with cache-write tokens.

## Archive notes

- Archived 2026-12-18. Evals (task 10.3): no eval suite exists until `add-eval-harness`; all 34 scenarios in this
  change's delta specs are covered by pytest tests of the same name, so 10.3 is satisfied by 10.1.
- Tasks 9.1-9.6 came from `/opsx:verify` on 2026-12-18 (W1, W2, S1-S4).
