# Proposal: add-proxy-baseline

## Why

TokenSaver is meant to sit between a support chatbot and its LLM provider, but there is no gateway yet, and every
later saving (caching, routing, compression, budgets) has to hook into one. This change builds the plain
pass-through proxy that always uses the large model. It is also the "large-model-only" baseline that all cost and
quality results are measured against.

## What Changes

- New FastAPI app factory `tokensaver.gateway.app:create_app` (`make run` starts it with `uvicorn --factory`) with an
  OpenAI-compatible `POST /v1/chat/completions`, non-streaming and streaming (Server-Sent Events). As with OpenAI, a
  stream's usage-only chunk reaches the client only when it sets `stream_options.include_usage`. Every request goes to
  `LARGE_MODEL`, whatever `model` the client sends.
- `max_tokens` is capped at `MAX_OUTPUT_TOKENS` (256), as CLAUDE.md requires.
- Upstream failures come back as OpenAI-style error bodies (`{"error": {"message", "type", "param", "code"}}`).
  A request timeout returns 504. A "model still loading" failure is retried once before it reaches the client.
- A `Provider` interface (`chat`, `stream`, `count_tokens`) with an Ollama adapter (the `openai` SDK with
  `base_url=OLLAMA_BASE_URL`). A Claude adapter stub refuses to construct or run while `MAX_SPEND_USD=0`.
- Tenants authenticate with `Authorization: Bearer <api key>`. Keys are random, shown once at creation and stored
  only as a SHA-256 hash in a new PostgreSQL `tenants` table. A CLI command creates and revokes keys.
- `GET /healthz` (no auth) checks Redis, PostgreSQL and Ollama, and returns 200 or 503 with a status per component.
- Typed settings (`pydantic-settings`) for every value read from `.env`.
- Database migrations with Alembic, run with a new `make db-migrate` target.
- Pytest markers `db` (needs `make up`; runs in `make test`) and `ollama` (needs the local model; skipped by
  default, run with `make test-ollama`).

**Depends on:** none; this is the first planned change. `add-cost-accounting` builds on its `Provider.count_tokens`
and on the response `usage` passed through here.

**Out of scope:**
- Request and cost logging, and projected-cost reporting (`add-cost-accounting`).
- Routing to `SMALL_MODEL`, caching, compression, guardrails and budgets (their own changes).
- Circuit breakers, fallbacks and retries beyond the single "model loading" retry (`add-reliability`).
- Prometheus metrics (`add-observability`).
- Endpoints other than chat completions (`/v1/completions`, `/v1/embeddings`, `/v1/models`), tool calling, and
  `n > 1`.
- A real call to any paid provider.

## Capabilities

### New Capabilities
- `chat-completions-api`: the OpenAI-compatible chat completions endpoint: request handling, forwarding to the
  large model, streaming, output-token cap, error mapping, timeout and the model-loading retry.
- `tenant-auth`: API-key authentication of tenants, hashed key storage, and creating and revoking keys.
- `llm-providers`: the `Provider` interface, the Ollama adapter, and the zero-spend guard on paid adapters.
- `health-check`: the `GET /healthz` dependency check.

### Modified Capabilities
None. `openspec/specs/` is empty.

## Impact

- **New code:** `src/tokensaver/settings.py`; `src/tokensaver/gateway/` (app, routes, errors, SSE);
  `src/tokensaver/providers/` (new package: interface, Ollama, Claude stub); `src/tokensaver/tenants/` (new
  package: model, store, CLI); `migrations/` (Alembic); tests in `tests/`.
- **New folders:** `src/tokensaver/providers/`, `src/tokensaver/tenants/`, `migrations/`.
- **New dependencies:** `sqlalchemy[asyncio]` (adds `greenlet`, which the async engine needs and is not installed
  today), `alembic`. No new dev dependencies: tests use `httpx2.MockTransport`, which ships with the `openai` SDK.
- **New env vars** (added to `.env.example`):
  - `REQUEST_TIMEOUT_S=60`
  - `MODEL_LOADING_RETRY_DELAY_S=3`
  - `HEALTHZ_TIMEOUT_S=2`
- **Existing env vars now read:** `DATABASE_URL`, `REDIS_URL`, `PROVIDER`, `OLLAMA_BASE_URL`, `LARGE_MODEL`,
  `MAX_OUTPUT_TOKENS`, `MAX_SPEND_USD`.
- **Makefile:** new `db-migrate` and `test-ollama` targets; `run` uses `uvicorn --factory`; `lint` type-checks
  `tests` as well as `src`.
- **pyproject.toml:** `db` and `ollama` pytest markers, plus `addopts = "-m 'not ollama'"`.
- **`make test` now needs `make up`:** the `db` tests use the real PostgreSQL. They fail with a "run `make up`"
  message, not a silent skip, when it is down.
- **API:** new public endpoints `POST /v1/chat/completions` and `GET /healthz` on port 8000.
