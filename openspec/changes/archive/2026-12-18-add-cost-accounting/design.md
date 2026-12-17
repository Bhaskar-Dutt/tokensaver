# Design: add-cost-accounting

## Context

See proposal.md for the motivation. What exists after `add-proxy-baseline`:

- `gateway/proxy.py`:
  - The non-streaming handler sets `request.state.usage` after `complete()`.
  - The streaming path sets it from the usage chunk inside `_sse`, while the body is streaming, so nothing
    running after `call_next` can see it.
  - `_sse` already closes the upstream stream in its `finally`.
- `config/prices.yaml` has `profiles.<name>.stand_in` (local model → Claude model) and
  `profiles.<name>.models` (Claude model → USD per million tokens for `input`, `output`, `cache_write`,
  `cache_write_1h`, `cache_read`). `.env.example` already sets `PRICE_PROFILE=claude-list-2026-12`.
- `ClaudeProvider` refuses on construction and on every call while `MAX_SPEND_USD <= 0`. That check is private
  to the adapter.
- How Starlette 1.10 ends a stream when the client disconnects (checked in `starlette/responses.py`):
  - ASGI spec before 2.4: the stream runs in an anyio task group whose cancel scope is cancelled. anyio
    cancellation is level-triggered, so every `await` in the generator's `finally` is cancelled again unless it
    runs in a shielded scope. Uvicorn 0.57 reports spec 2.3, so this is the path the real server takes.
  - ASGI spec 2.4 or later: `send` raises `OSError`, which becomes `ClientDisconnect`. The `async for` stops
    without closing the generator, so its `finally` only runs when the generator is garbage-collected, at an
    unknown time.

## Goals / Non-Goals

**Goals:**
- Exactly one log row per request on every path (ok, error, refused, cancelled), written by one function.
- A streamed request's row is written as soon as its stream ends, on both ASGI disconnect paths.
- Costs are computed with exact decimal arithmetic and fixed at write time, so later price changes never rewrite
  history.

**Non-Goals:**
- Async batching or a write queue for log rows. One insert per request is enough at this scale.
- Time to first token or other observability metrics (`add-observability`).

## Decisions

### 1. Package layout

New package `src/tokensaver/accounting/`:

- `prices.py`: `PriceTable` and `ModelPrice`, loading and validation, `price_for(model)` and
  `projected_cost(...)`.
- `models.py`: `RequestLogRow`, the SQLAlchemy table.
- `store.py`: a `UsageStore` protocol with `insert(row)` and `daily(tenant_id, start, end)`, plus
  `PostgresUsageStore`.
- `recorder.py`: the `UsageRecord` dataclass, `record_usage(...)` and `StreamAccounting`.

The `/v1/usage` route lives in `gateway/usage.py`. The spend guard lives in `providers/guard.py`, because it is
part of the provider contract (`llm-providers`) and not of accounting.

### 2. Price table: loaded once, validated at startup, frozen per row

`PriceTable.load(path, profile)` parses the YAML at app startup into frozen dataclasses with `Decimal` rates.

- Resolving a model: its stand-in if it has one; otherwise the model itself if the profile lists its prices;
  otherwise `UnpricedModelError(model, profile)`.
- `create_app` calls `price_for(settings.large_model)` once, so a missing stand-in or profile fails startup with
  an error naming the model or profile, before any request.
- Each row stores `model`, `stand_in_model`, `price_profile` and the computed `projected_cost_usd`.

Alternative considered: computing the cost at query time from the stored token counts. It lost because a later
price edit would silently change past reports, and every report query would need the YAML.

### 3. Cost arithmetic

```
cost = ((input - cached) * input_rate + cached * cache_read_rate + output * output_rate) / 1_000_000
```

- All values are `Decimal`. The column is `NUMERIC(20, 12)`: 12 decimal places hold the cost of one token at
  the cheapest rate (0.01 USD per million = 1e-8) exactly.
- The cache route short-circuits the formula to `Decimal(0)`.
- `/v1/usage` returns costs as JSON numbers rounded to 12 decimal places.
- `cached` comes from `usage.prompt_tokens_details.cached_tokens` when the provider reports it, otherwise 0.
  Ollama reports none today.
- Cache-write tokens are left to `add-prompt-caching`.

### 4. `request_log` table (migration `0002`)

| Column | Type | Notes |
|---|---|---|
| `id` | `BIGINT IDENTITY` | primary key |
| `request_id` | `UUID` | unique |
| `tenant_id` | `BIGINT` | foreign key to `tenants.id` |
| `created_at` | `TIMESTAMPTZ` | when the request arrived, taken from the request-id middleware; not the insert time, which can be much later for a stream |
| `route` | `TEXT` | check: in (`large`, `small`, `cache`) |
| `cache_hit` | `BOOL` | |
| `stream` | `BOOL` | |
| `model` | `TEXT` | |
| `stand_in_model` | `TEXT` | |
| `price_profile` | `TEXT` | |
| `input_tokens` | `INT` | |
| `cached_input_tokens` | `INT` | |
| `output_tokens` | `INT` | |
| `usage_estimated` | `BOOL` | |
| `projected_cost_usd` | `NUMERIC(20,12)` | |
| `latency_ms` | `INT` | |
| `status` | `TEXT` | check: in (`ok`, `error`, `cancelled`, `refused`) |
| `error_type` | `TEXT` | null |

Check constraints:
- `(route = 'cache') = cache_hit`
- `NOT cache_hit OR projected_cost_usd = 0`
- token counts are 0 or more
- `cached_input_tokens <= input_tokens`

Index: `(tenant_id, created_at)`, for the usage report and the later budget queries.

There is no text column, so a prompt or completion cannot be stored by accident.

### 5. Request id and start time: a pure ASGI middleware

A small ASGI middleware does three things for every HTTP request:
- generates `uuid4()`;
- records `time.monotonic()` and `datetime.now(UTC)` in `scope["state"]`, which becomes `request.state`;
- adds `X-Request-ID` to the `http.response.start` message.

A client's `X-Request-ID` header is ignored.

**Unexpected 500s.** Starlette sends the response for an unhandled exception from `ServerErrorMiddleware`, which
always sits outside every added middleware, so that one response never passes through this middleware. The
generic `Exception` handler runs there and reads the request id from `request.state` (the scope's state dict is
shared with the inner layers), so it adds `X-Request-ID` to the 500 itself. The 500 and the log row then carry
the same id, like every other response.

Alternatives considered for the 500 path:
- A pure ASGI wrapper around the whole app. `create_app` must return the FastAPI object: `uvicorn --factory`,
  `app.state`, the lifespan and the tests all use it, and a wrapper would hide it.
- Overriding `build_middleware_stack` to put this middleware outside `ServerErrorMiddleware`. That depends on
  Starlette's internal stack layout, and the generic handler already covers the only response it would fix.

Alternative considered: Starlette's `BaseHTTPMiddleware`. It lost because it wraps streaming bodies in its own
task and changes how a client disconnect cancels the stream, which decision 7 depends on.

### 6. One recording function

`record_usage(store, prices, record, timeout_s)` takes a `UsageRecord` and does the rest:

- `UsageRecord` holds: request id, tenant, model, route, stream flag, start times, status, error type, token
  counts, and whether the counts are estimated.
- `record_usage` prices the record and inserts the row inside one `anyio.move_on_after(timeout_s, shield=True)`
  scope. The scope is shielded, so the write survives the request's cancellation, and it has its own deadline.
- **Why the deadline:** a shielded scope ignores cancellation from outside. Without its own deadline, a hung or
  very slow database would keep a request alive forever after its client disconnected and after Starlette
  cancelled it, along with its task and its upstream connection. The deadline is the only thing that can end that
  wait.
- **Timeout setting:** `timeout_s` is `USAGE_WRITE_TIMEOUT_S`.
  - Default 2 s; allowed range (0, 5].
  - The docs recommend 2 to 5 s for deployments. Tests use small values such as 0.2 s to stay fast.
  - A value outside the range stops the gateway at startup (decision 12).
- **On timeout** (the scope's `cancelled_caught`), the gateway does two things:
  - logs at ERROR level, with `log.error`, because the cost data is lost. The entry holds the request id and the
    unsaved usage: tenant id, model, route, status, input, cached-prefix and output tokens, `usage_estimated` and
    the projected cost.
  - increments the `usage_write_timeouts_total` counter.

  The record is not retried. Message and completion text are never logged.
- **The counter:** `usage_write_timeouts_total` is an integer in a small `UsageMetrics` object on `Services`. It
  needs no new dependency. Tests read it directly. `add-observability` will export it under the same name as a
  Prometheus counter.
- Any other exception is logged at ERROR level with `log.exception` and the request id, then swallowed.
- `UnpricedModelError` is logged the same way. Startup validation makes it unreachable for `LARGE_MODEL`.
- **Idempotent per request id:**
  - `request_id` is `UNIQUE` in `request_log` (decision 4).
  - The insert is `INSERT ... ON CONFLICT (request_id) DO NOTHING`, and `UsageStore.insert` returns whether it
    wrote a row.
  - A second record for the same request id leaves the first row unchanged. It is logged at debug level only and
    is not an error.
  - The database owns this guarantee. The once-only flag in decision 7 only saves a round trip.

Both paths call it:

- **Non-streaming:** the handler wraps `complete()`:
  - success: status `ok` with the exact usage, or with estimated counts and `usage_estimated = true` if the
    provider reported none (decision 9);
  - `PaidProviderDisabled`: status `refused`;
  - any other `ProviderError`: status `error`, with the error type from `from_provider_error`;
  - any other exception: status `error`, error type `server_error`;
  - then it re-raises, so the existing error handlers still answer.

  The insert is awaited before the response returns, which takes at most `USAGE_WRITE_TIMEOUT_S`.
- **Streaming:** an error before the first chunk is recorded the same way, in the handler. Everything after that
  is decision 7.

### 7. Streaming: record in the generator's `finally`, and guarantee that `finally` runs

`StreamAccounting` is a small mutable object created per streamed request. `_sse` updates it as chunks pass:

- `usage` when the usage chunk arrives;
- `streamed_chars`, adding the length of every content delta relayed;
- `status` and `error_type` when the stream ends with an error event.

The generator's `finally` closes the upstream stream (as today) and then calls `accounting.finish()`. `finish()`
sets its done flag before doing any work. So it runs once, whatever calls it and in whatever order, and a write
that timed out is never retried by the second caller. It does this:

- **Usage known:** exact counts, status `ok`, unless an error was set.
- **Usage unknown:**
  - input = ceil(message characters / 3.5);
  - output = ceil(streamed characters / 3.5);
  - `usage_estimated = true`;
  - status `cancelled` when the generator was closed early, or `error` / `timeout` mapping as set.

`finish()` then calls `record_usage`, which shields itself, so it completes even under the task-group
cancellation that uvicorn's ASGI 2.3 path causes.

For the ASGI 2.4 `OSError` path, and for a body iterator that never started, `AccountedStreamingResponse`
subclasses `StreamingResponse`. Its `__call__` wraps `super().__call__` in a `finally` that runs inside
`anyio.move_on_after(usage_write_timeout_s, shield=True)`. That is a shielded scope with a deadline, for the same
reason as in decision 6: closing the upstream connection can hang too. Inside it, the `finally`:
- calls `await self.body_iterator.aclose()`, which runs the generator's `finally` now rather than at garbage
  collection;
- calls `accounting.finish()`, which does nothing if the generator already recorded the request.

A request that finishes normally reaches both the generator's `finally` and this one. The done flag and the unique
request id together keep it to one row.

**Disconnect behaviour by ASGI version.** This was checked against `starlette/responses.py` 1.10.0:
- **ASGI before 2.4:** Starlette runs the stream in an anyio task group and cancels it on `http.disconnect`.
  Cancellation is level-triggered, so cleanup must run in a shielded scope.
- **ASGI 2.4 and later:** `send` raises `OSError`, which becomes `ClientDisconnect`. The generator is never
  closed, so this subclass closes it.

Uvicorn 0.57.0 reports ASGI 2.3 (`"spec_version": "2.3"` in its HTTP protocols), so the real server takes the
first path. A short comment on `AccountedStreamingResponse` states this.

On the ASGI 2.4 path, `AccountedStreamingResponse` catches the `ClientDisconnect` itself and logs it at debug
level: the client is gone, nothing failed, and the row already records it as `cancelled`. A registered exception
handler cannot do this. Starlette refuses to call one once the response has started (it raises `RuntimeError`
instead), and before the response starts FastAPI turns any error while reading the body, a disconnect included,
into a 400.

`_sse` also catches any other exception, which is a gateway bug rather than a provider failure. It logs it with
`log.exception` and the request id, sets the error type to `server_error`, and ends the stream with a final
`server_error` event, so the row is `error`, not `cancelled`.

**Pinned versions.** `uv.lock` pins starlette 1.10.0, uvicorn 0.57.0 and anyio 4.16.0, confirmed on 2026-12-17 with
`uv lock --check` passing. `pyproject.toml` has only lower bounds, so an upgrade happens only through a deliberate
`uv lock --upgrade`. The disconnect tests catch a change in behaviour before such an upgrade is committed.

Tests drive both paths: a raw ASGI scope with spec 2.3 and `http.disconnect`, and one with spec 2.4 whose `send`
raises `OSError`. Because they set `spec_version` themselves, they test Starlette's behaviour on both paths
whatever uvicorn reports.

Alternatives considered:
- Middleware after `call_next`, or a Starlette `BackgroundTask`. The middleware sees no usage until the body is
  done, and a background task does not run when the client disconnects.
- `asyncio.shield(insert)`. The awaiting code is still cancelled, so the write can neither be timed out nor
  logged, and tests cannot wait for it deterministically.

### 8. Estimates use no safety margin

Estimated rows use ceil(characters / 3.5), not the reservation formula with its 20% margin (`estimate_tokens`).

- The margin exists to over-reserve a budget. A logged estimate should be the best guess.
- Input characters are counted with the same `ChatMessage.text_length()` the reservation estimate uses, so the
  two stay comparable.
- The helper `estimate_text_tokens(chars)` uses the integer formula `(2 * chars + 6) // 7`.

### 9. Status and error mapping

| Outcome | Status | error_type | Tokens |
|---|---|---|---|
| Success | `ok` | null | exact |
| Spend guard refusal | `refused` | `provider_disabled` | 0 |
| Success, but the provider reported no usage (non-streaming) | `ok` | null | estimated from the message and completion text, `usage_estimated = true` |
| Provider failure before any output reached the client (non-streaming, or before the first chunk) | `error` | the OpenAI `type` the client got (`provider_error`, `timeout`, `model_loading`, `invalid_request_error`) | 0, cost 0 |
| Unexpected gateway error before any output (a bug) | `error` | `server_error` (the client gets a 500) | 0, cost 0 |
| Failure after streaming started | `error` | the type in the final error event (`provider_error`, `timeout`, or `server_error` for a bug) | estimated |
| Client disconnect before the usage chunk | `cancelled` | null | estimated |

The real Claude API does not bill a failed request. It does bill one cut off by a client-side timeout; treating
that case as zero cost is accepted (see Risks).

### 10. Spend guard

- `Provider` gains `paid: ClassVar[bool] = False`; `ClaudeProvider.paid = True`.
- `providers/guard.py` has `ensure_spend_allowed(provider, settings)`, which raises
  `PaidProviderDisabled("paid providers are disabled while MAX_SPEND_USD=0")` when
  `provider.paid and settings.max_spend_usd <= 0`.
- It is called in `complete()` and in `_first_chunk()` before every `chat`/`stream` attempt, the retry
  included, so the provider is never called.
- `ClaudeProvider._refuse_if_disabled` calls it too, so there is one rule.
- Above 0 the guard allows the call (a real-money cap is out of scope).
- Tests use a `FakeProvider` with `paid = True`. The real `ClaudeProvider` cannot be used because it already
  refuses at construction.

### 11. `/v1/usage`

- **Route and auth:** `GET /v1/usage` in `gateway/usage.py`, authenticated with the existing `require_tenant`
  dependency.
- **Parameters:**
  - `tenant`, `from` and `to` are read as optional strings and parsed by hand, so each error is an
    OpenAI-style 400 whose `param` is `from` or `to`. FastAPI's own validation would report `query.from`.
  - A range error (`from` after `to`, or more than 366 days) names `from`.
  - A tenant mismatch raises `OpenAIError(403, ..., "permission_error")`.
  - An empty value (`?tenant=&from=&to=`) counts as absent, so it gets the default.
- **Defaults:** `from` and `to` come from an injectable clock, `Services.clock` (default `datetime.now(UTC)`),
  so the current-month test is deterministic.
- **Query:**
  ```sql
  SELECT (created_at AT TIME ZONE 'UTC')::date AS day, count(*),
         count(*) FILTER (WHERE usage_estimated), sum(...)
  WHERE tenant_id = :t
    AND created_at >= :from_utc_midnight AND created_at < :to_plus_one_utc_midnight
  GROUP BY day
  ```
  Python fills in the missing days and computes the totals.
- **Response:** the fixed label strings live in one constant.

### 12. Wiring

- **`Services`** gains:
  - `prices: PriceTable`
  - `usage: UsageStore`
  - `clock: Callable[[], datetime]`
  - `metrics: UsageMetrics`, which holds `usage_write_timeouts_total` (decision 6)
- **`create_app`** gains `usage_store` and `clock` parameters:
  - The price table is always loaded from `PRICES_FILE`; tests point that at the real `config/prices.yaml` or
    at a temporary file.
  - `PostgresUsageStore` shares the existing engine.
- **Tests:**
  - `tests/fakes.py` gains an `InMemoryUsageStore` and a paid `FakeProvider` option.
  - SQL grouping and UTC behaviour are tested against PostgreSQL under the `db` marker.
- **Settings:**
  - `price_profile: str`, required.
  - `prices_file: Path = Path("config/prices.yaml")`.
  - `usage_write_timeout_s: float = 2.0`, with a field validator that accepts only values greater than 0 and at
    most 5.
    - Anything else raises `ValueError("USAGE_WRITE_TIMEOUT_S must be greater than 0 and at most 5 seconds (got
      X); 2-5 s is recommended")`.
    - Pydantic reports that message together with the field name. `get_settings()` runs inside `create_app`, so
      `make run` (`uvicorn --factory`) refuses to start with this error before it serves anything.
    - See decision 6 for the recommended range.

### 13. Dependencies

- **`pyyaml`**, declared directly; it is already installed via `uvicorn[standard]`.
  - Alternative: convert the price table to TOML and read it with the standard library's `tomllib`.
  - It lost because `config/prices.yaml` is the documented format, referenced in CLAUDE.md and `.env.example`,
    and YAML adds no new install.
- **`types-PyYAML`**, a dev dependency, keeps mypy strict on the loader.
- **`anyio`**, declared directly; it is already installed via Starlette. It is needed for the shielded scope and
  `move_on_after`.
  - Alternative: `asyncio.shield`, which lost for the reason given in decision 7.

### 14. Memory and latency on the 8 GB Mac

- This change loads no model, index or dataset, and does not touch which Ollama model is loaded.
- The price table is a few hundred bytes, parsed once at startup.
- Each request adds one local PostgreSQL insert (typically 1 to 3 ms), capped at `USAGE_WRITE_TIMEOUT_S`.
- A usage query over one month is one indexed range scan.

## Risks / Trade-offs

- **A slow or down PostgreSQL adds up to `USAGE_WRITE_TIMEOUT_S` to every response.** Mitigations: the timeout
  is short (2 s), failures are logged, and `/healthz` already reports PostgreSQL. A write queue is possible later
  if measurements call for it.
- **Rows are lost if the process is killed mid-stream, or if an insert fails.** This is accepted for a projected
  cost log. Failures appear in the error log with the request id.
- **Estimated rows are approximate.** Llama's tokenizer averages nearer 4 characters per token than 3.5, so
  estimates run slightly high. Mitigations: rows are flagged `usage_estimated`, and the report counts
  `estimated_requests`.
- **Non-streaming failures, timeouts included, are logged at zero cost, though the real API bills a request cut
  off by a client-side timeout.** This understates cost only for rare timeouts. The status and error type make
  them countable.
- **The design depends on Starlette's stream-cancellation internals.** Mitigations: both ASGI disconnect paths
  have tests, and starlette 1.10.0, uvicorn 0.57.0 and anyio 4.16.0 are pinned in `uv.lock` (decision 7).
- **A usage row is lost when its write times out.** This is accepted, so that a hung database cannot hold
  requests open. The ERROR entry carries the unsaved usage, so the numbers can be recovered from the logs, and
  `usage_write_timeouts_total` shows how often it happens.
- **The request log grows without bound.** Retention is out of scope. The `(tenant_id, created_at)` index keeps
  reports fast.

## Migration Plan

1. `make db-migrate` applies `0002_create_request_log`. The table is new, so no backfill is needed.
2. `.env` needs `PRICE_PROFILE`. It is already in `.env.example`, and the developer's `.env` was copied from it.
   The new optional settings have defaults.
3. Rollback: `uv run alembic downgrade 0001` drops `request_log`, then revert the code. No other table changes.
