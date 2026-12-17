# Proposal: add-cost-accounting

## Why

The project's headline goal is a 50% cut in projected LLM cost, but today the gateway records nothing about the
requests it serves. Every later change (prompt caching, the model router, the semantic cache, tenant budgets,
evals, observability) needs one trusted, per-request record of tokens and projected cost to prove its saving.
This change adds that record, a per-tenant usage report, and a single spend guard that every paid call passes.

## What Changes

- **Request log in PostgreSQL.** One row per chat completion that passes authentication and validation, whether
  it succeeds, fails, is cancelled by the client or is refused by the spend guard. Fields: request id, tenant,
  model, stand-in model, price profile, input tokens, cached-prefix tokens, output tokens, whether usage was
  estimated, latency, projected cost, route taken (`large`/`small`/`cache`), cache-hit flag, stream flag,
  status and error type. Prompt and completion text are never stored.
- **Projected cost from `config/prices.yaml`.** Each local model is priced as the Claude model it stands in for,
  in the profile named by `PRICE_PROFILE`. Uncached input, cached-prefix input and output tokens are each priced
  at their own rate. A model with no stand-in and no price of its own is rejected: the gateway refuses to start
  if `LARGE_MODEL` cannot be priced. A cache hit always has zero projected cost.
- **One shared `record_usage` path** for streaming and non-streaming requests. Streamed requests are recorded from
  the stream generator's `finally` block, because their usage only arrives with the last chunk (middleware after
  `call_next` sees nothing). A client that disconnects mid-stream produces a row with estimated input tokens and
  estimated output tokens so far, marked `usage_estimated=true`.
- **Request id.** Every chat completion gets a gateway-generated id, returned in an `X-Request-ID` response header
  and stored on its log row.
- **`GET /v1/usage?tenant=&from=&to=`.** Projected cost and tokens per UTC day for the calling tenant, every day in
  the range listed (zeros included), with totals, always labelled "projected at Claude list prices". A tenant key
  sees only its own usage; naming another tenant returns 403.
- **Spend guard.** One guard function decides whether a provider call may spend money. Every provider declares
  whether it is paid; the gateway checks the guard before every call to a paid provider (retries included) and
  refuses with 503 `provider_disabled` while `MAX_SPEND_USD=0`, without calling the provider. The Claude adapter
  stub uses the same guard for its own refusals.

## Capabilities

### New Capabilities
- `cost-accounting`: the per-request log, projected-cost calculation from the price table, stand-in resolution,
  the shared recording path for streaming and non-streaming requests, estimated usage on disconnect, and the
  request id.
- `usage-reporting`: `GET /v1/usage`, the per-tenant daily report of projected cost and tokens.

### Modified Capabilities
- `llm-providers`: adds a requirement that every paid provider call passes the gateway's spend guard first. The
  existing "Paid providers refuse while spending is disabled" requirement is unchanged.

## Dependencies on earlier changes

- `add-proxy-baseline` (archived): the chat completions endpoint, the `Provider` interface, tenant auth, the
  Claude adapter stub and the `PaidProviderDisabled` error this change builds on.

Later changes that build on this one: `add-prompt-caching` (adds cache-write tokens to the row and the price
calculation), `add-model-router` (first `small` route), `add-semantic-cache` (first `cache` route),
`add-tenant-budgets` (settles reservations with the projected cost computed here), `add-observability`.

## Out of scope

- Any cache, the model router or budgets: until those changes land, every logged route is `large` and no row is
  a cache hit. The `cache` route and its zero-cost rule are specified and unit-tested here so those changes only
  call `record_usage`.
- Cache-write tokens and their price (`cache_write`, `cache_write_1h`): added by `add-prompt-caching`.
- Enforcing a real-money ceiling when `MAX_SPEND_USD > 0`. No paid adapter exists yet; the guard only allows the
  call. The first change that implements a paid adapter must add real spend tracking.
- An operator view across tenants or an admin key (later, `add-observability`).
- Accepting a client-supplied request id; retention or purging of log rows; dashboards.

## New env vars, dependencies and folders

- Env vars:
  - `PRICE_PROFILE`: already in `.env.example`; now read and required.
  - `PRICES_FILE`: optional, default `config/prices.yaml`.
  - `USAGE_WRITE_TIMEOUT_S`: optional.
    - Default 2; allowed range (0, 5]. 2 to 5 s is recommended for deployments, and the gateway refuses to start
      outside the range.
    - It is the longest a log write may hold up a response.
    - A timed-out write is logged at ERROR level with the request id and the unsaved usage, and increments the
      `usage_write_timeouts_total` counter.
- Dependencies:
  - `pyyaml`: already installed through `uvicorn[standard]`; now declared directly.
  - `anyio`: already installed through Starlette; now declared directly, for its shielded cancel scope.
  - `types-PyYAML`: dev dependency, for mypy.
- Folders and files:
  - `src/tokensaver/accounting/`: price table, request-log model, recorder and usage queries.
  - `migrations/versions/0002_create_request_log.py`.

## Impact

- Code:
  - `gateway/proxy.py`: records every request, and runs the spend guard before each provider call.
  - `gateway/app.py`: loads the price table at startup, adds the usage store and a request-id ASGI middleware,
    and mounts the usage route.
  - `providers/base.py`: a `paid` flag on `Provider`.
  - `providers/claude.py`: uses the shared guard.
  - `settings.py`: the new env vars.
- API:
  - New `X-Request-ID` header on chat completion responses.
  - New `GET /v1/usage` endpoint.
  - New 403 `permission_error` for a tenant mismatch.
  - Existing request and response bodies are unchanged.
- Database: a new `request_log` table with an index on `(tenant_id, created_at)`. `make db-migrate` is required.
- Latency: one PostgreSQL insert per request, at most `USAGE_WRITE_TIMEOUT_S`. A failed insert is logged and never
  fails the request.
