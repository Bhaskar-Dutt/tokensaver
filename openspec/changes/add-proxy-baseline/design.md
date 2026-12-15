# Design: add-proxy-baseline

## Context

See proposal.md for why. The relevant current state, checked while planning:

- `src/tokensaver/` holds only empty packages. No settings module, app or database layer exists yet.
  `pyproject.toml` declares the script `tokensaver = "tokensaver:main"`, which is still the uv "Hello" stub.
- Installed: fastapi 0.168, starlette 1.10, openai 3.69.1, httpx 0.29, sqlalchemy 2.1.10, psycopg 3.3.10,
  redis 8.2.1, pydantic-settings 2.16, uvicorn 0.57.
- **openai 3.69 is built on `httpx2`, not `httpx`.** Its transports, and any mock passed to it, must come from
  `httpx2` (`httpx2.MockTransport` is available). The project's own code uses `httpx`.
- **SQLAlchemy's async engine needs `greenlet`, which is not installed.** `import sqlalchemy.ext.asyncio` fails
  today.
- Ollama's OpenAI-compatible API, measured on this machine:
  - Errors already come back in OpenAI shape: an unknown model gives 404 `not_found_error`, an empty `messages`
    gives 400 `invalid_request_error`.
  - Switching from the loaded 3B model to the 1B model **blocks for about 2.5 s and then returns 200**; it does
    not return a "loading" error.
  - Streams are `data: {chat.completion.chunk}` lines, with a usage chunk when `stream_options.include_usage` is
    set.

## Goals / Non-Goals

**Goals:**
- Pass requests through without changing them, so this proxy is a faithful large-model-only baseline.
- Build the gateway from injectable parts (provider, tenant store, health checks), so the spec scenarios run
  without Ollama, and the later router, cache and budget changes slot in without reworking it.

**Non-Goals:**
- Lowering latency or raising throughput: one uvicorn worker is enough here.
- Caching tenant-key lookups. Each request makes one indexed query; `add-tenant-budgets` can add a cache if
  measurements call for one.

## Decisions

### 1. App factory with injected dependencies
`create_app(settings=None, provider=None, tenant_store=None, health_checks=None) -> FastAPI` builds any dependency
not passed in, inside the app's lifespan (so importing the module opens no connections). With no `settings` it calls
`get_settings()` at call time. There is no module-level `app`: `make run` starts
`uvicorn --factory tokensaver.gateway.app:create_app`, so importing the module needs no `.env` or environment
variables (a module-level app made every test import fail without `.env`; found by verify). Tests pass fakes. *Alternative:* FastAPI `dependency_overrides`
only. *Lost because* overrides cannot replace lifespan-created resources such as the provider or the engine.

### 2. Provider interface: openai types for responses, our own model for requests
`Provider` is an `abc.ABC`:
- `async chat(req) -> ChatCompletion`
- `stream(req) -> AsyncIterator[ChatCompletionChunk]`
- `count_tokens(messages) -> int`

Response types are the `openai` SDK's own `ChatCompletion` and `ChatCompletionChunk`, so we don't redefine the
OpenAI schema. The request is our pydantic `ChatCompletionRequest` with `extra="allow"`: it validates the fields we
use (`messages`, `stream`, `max_tokens`, `max_completion_tokens`, `model`) and passes every other OpenAI parameter
through unchanged.

Provider errors form one hierarchy: `ProviderTimeout`, `ModelLoading`, `ProviderBadRequest`,
`ProviderUpstreamError(status)` and `PaidProviderDisabled`. The gateway maps only these, never SDK exceptions.

*Alternative:* forward raw dicts. *Lost because* the cap and model override would then edit untyped data, and
`count_tokens` and the later router need parsed messages.

### 3. Ollama adapter: openai SDK, retries off, one HTTP stack per concern
`openai.AsyncOpenAI(base_url=OLLAMA_BASE_URL, api_key="ollama", max_retries=0, timeout=REQUEST_TIMEOUT_S)`, with an
optional injected `http_client` (`openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(...))` in tests).
`max_retries=0` matters: the SDK retries twice by default, which would hide the single retry the spec allows and
triple the wait on a timeout. Streams request `stream_options={"include_usage": True}`, so `add-cost-accounting`
gets exact counts.

Error mapping inside the adapter:

| SDK exception | Provider error |
|---|---|
| `APITimeoutError` | `ProviderTimeout` |
| `APIStatusError` with status 503, or `APIConnectionError` (Ollama restarting or busy loading) | `ModelLoading` |
| `APIStatusError` with status 400 or 422 | `ProviderBadRequest(message, param)` |
| any other `APIStatusError` | `ProviderUpstreamError(status, message)` |

*Alternative:* call Ollama's native `/api/chat` with `httpx`. *Lost because* CLAUDE.md fixes the openai SDK, and
the native API would need a second translation layer back to OpenAI format.

### 4. "Model loading" is two mechanisms, not one
The measurement above shows that a model switch usually **blocks** rather than fails, so the request deadline
covers most loading (a 2.5 s load is well within 60 s). The explicit retry covers the cases that do fail fast: a
503, or a refused connection while Ollama restarts. The retry waits `MODEL_LOADING_RETRY_DELAY_S` (default 3 s,
just above the measured 2.5 s switch) and happens only before the first byte reaches the client.

### 5. Streaming: peek the first chunk before committing to a 200
For `stream: true`, the gateway pulls the first chunk from the provider, with the loading retry and the deadline,
before it builds the `StreamingResponse`. Failures before the first chunk therefore still get a real status code
(503, 504, 502) and a JSON error body. After the first chunk, a failure becomes a final `data: {"error": ...}`
event with no `[DONE]`, which is what OpenAI clients raise on.

**Usage chunks.** The adapter always asks Ollama for a final usage-only chunk (decision 3). The gateway records its
counts on `request.state.usage` (non-streaming responses record `completion.usage` the same way) for
`add-cost-accounting`. It forwards the chunk itself only when the client sent `stream_options.include_usage: true`,
as OpenAI does. Forwarding it unasked broke the common client loop `chunk.choices[0]` with an `IndexError` (found
by verify against the real model).

Chunks are written as `data: {chunk.model_dump_json(exclude_unset=True)}\n\n`. `exclude_unset` keeps exactly what
upstream sent, including `finish_reason: null`. If the client disconnects, the upstream iterator is closed in a
`finally`, so Ollama stops generating.

*Alternative:* `sse-starlette`. *Lost because* it is a new dependency for about 15 lines of code, and it commits to
200 before the first chunk exists.

### 6. One deadline per request
`asyncio.timeout(REQUEST_TIMEOUT_S)` wraps the whole provider interaction, including the retry and the whole
stream. The SDK timeout is set to the same value as a backstop. At the 256-token output cap, measured 3B generation
takes well under 60 s, so a total deadline does not cut off normal answers.

### 7. OpenAI-style errors everywhere

| Cause | Status | `type` | `code` |
|---|---|---|---|
| Request body fails validation (`RequestValidationError`) | 400 | `invalid_request_error` | null; `param` = first failing field |
| Missing, unknown or revoked key | 401 | `invalid_request_error` | `invalid_api_key` |
| `ProviderBadRequest` | 400 | `invalid_request_error` | null |
| `ProviderUpstreamError` | 502 | `provider_error` | `upstream_<status>` |
| `ModelLoading` after the retry | 503 | `model_loading` | null |
| `ProviderTimeout` or deadline exceeded | 504 | `timeout` | null |

Exception handlers registered in `create_app` replace FastAPI's default 422 body, which the openai client cannot
parse as an API error.

### 8. Tenant keys: random token, SHA-256 digest, Postgres lookup
Keys are `ts_` + `secrets.token_urlsafe(32)`. The `tenants` table has these columns:
- `id` bigint identity primary key
- `name` text, unique
- `key_hash` char(64), unique
- `created_at` timestamptz
- `revoked_at` timestamptz, nullable

Auth is a FastAPI dependency that hashes the bearer token and calls `TenantStore.get_active(key_hash)`.

*Alternatives:*
- argon2 or bcrypt. *Lost because* those protect low-entropy passwords. A 256-bit random key cannot be
  brute-forced, while a slow hash costs about 100 ms per request and rules out an indexed lookup.
- HMAC with a server pepper. *Deferred:* it adds a secret to manage, for little gain on random keys.

### 9. Database: SQLAlchemy async + psycopg 3, Alembic migrations
- Runtime uses `create_async_engine(DATABASE_URL)`. The existing `postgresql+psycopg://` URL works for async and
  sync.
- Alembic runs sync, through the same URL, from `migrations/`, via `make db-migrate`.
- New dependencies: `sqlalchemy[asyncio]` (pulls in `greenlet`) and `alembic`.

*Alternatives:*
- Raw `psycopg` with hand-run SQL files. *Lost because* request, cost and budget tables follow in the next changes,
  and hand-rolled migrations stop scaling after the second one.
- asyncpg. *Lost because* psycopg 3 is already installed and does both sync and async.

### 10. CLI with argparse
`tokensaver.__init__:main` becomes an argparse CLI: `tokensaver tenants create <name>` and
`tokensaver tenants revoke <name>`. It reuses the async tenant store through `asyncio.run`.

*Alternative:* typer or click. *Lost because* each is a new dependency for two subcommands.

### 11. Health checks
- Three async checks run with `asyncio.gather`, each inside `asyncio.wait_for(HEALTHZ_TIMEOUT_S)`:
  - Redis: `redis.asyncio` PING.
  - PostgreSQL: engine `SELECT 1`.
  - Ollama: `httpx` `GET {OLLAMA_BASE_URL}/models`, checking that `LARGE_MODEL` is listed.
- `/v1/models` lists pulled models without loading one, so polling `/healthz` costs no model memory.
- The checks are a `dict[str, Callable[[], Awaitable[None]]]` that tests can replace.
- A failed check reports `error: <message>`, falling back to the exception's class name when the message is empty
  (`str(exc) or type(exc).__name__`).

### 12. Tests
- `tests/fakes.py` holds:
  - `FakeProvider`: scripted replies, chunks, errors and delays, and it records its calls. Like Ollama, its streams
    end with a usage-only chunk, so tests see what real clients see. It also records whether each stream was
    closed.
  - `InMemoryTenantStore`.
- App-level tests use `httpx.AsyncClient(transport=httpx.ASGITransport(app))`.
- The acceptance test starts uvicorn in a background thread on `127.0.0.1:<free port>`. The official client is
  then built with only `base_url` and `api_key`, as the spec requires: no custom `http_client`.
- `db` tests create a `tokensaver_test` database, migrate it with Alembic, and drop it at session end. They fail
  with "PostgreSQL not reachable: run `make up`" instead of skipping.
- `ollama` tests are deselected by `addopts = "-m 'not ollama'"`; `make test-ollama` runs `pytest -m ollama`.
- A test cancels a stream mid-way and asserts that the provider's stream was closed (decision 5).
- `make lint` runs mypy on `src` and `tests`.
- Every test function is named after its scenario (`test_<scenario_in_snake_case>`).

### Memory and latency on the 8 GB Mac
This change loads no model, index or dataset itself. The gateway forwards only to `LARGE_MODEL`, so Ollama only
ever holds `llama3.2:3b` (2.3 GB resident, measured with `ollama ps`). The small model is never requested, and the
two are never loaded together. The gateway process adds about 100 MB. Unit and integration tests use
`FakeProvider` and load no model. Only the opt-in `ollama` smoke test loads the 3B model (about 2.5 s cold).
`/healthz` never triggers a load.

## Risks / Trade-offs

- **Ollama's failure signals for loading are not documented, and the switch measured here blocked rather than
  failed.** Mitigation: the deadline handles blocking loads. 503s and refused connections are retried once. The
  `ollama` smoke test runs against the real server, and the mapping table sits in one function, easy to extend.
- **Two HTTP stacks (`httpx` for the app, health checks and app tests; `httpx2` inside the openai SDK).** A mock
  built on the wrong one silently doesn't apply. Mitigation: the adapter tests assert the upstream request count,
  so a mock that never fires fails loudly.
- **`make test` now needs PostgreSQL running.** Mitigation: the failure message names `make up`. CLAUDE.md already
  makes `make up` the daily default.
- **A total deadline could cut off a slow stream.** Mitigation: output is capped at 256 tokens, and the deadline
  is a setting.
- **Passing unknown OpenAI parameters through could send Ollama something it rejects.** Mitigation: that comes
  back as an upstream 400, which maps to a clear 400 for the client.

## Migration Plan

This is a new service with no data to migrate. Set it up with `make up`, `make db-migrate`,
`uv run tokensaver tenants create dev`, then `make run`. To roll back, run `uv run alembic downgrade base` and
revert the change. Nothing else depends on it yet.
