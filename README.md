# TokenSaver

An OpenAI-compatible gateway that sits between a customer-support chatbot and its LLM provider, built to cut LLM
cost without losing answer quality. It runs entirely on local models through Ollama and spends no money. See
`CLAUDE.md` for the project rules and `openspec/` for the specs.

**Current state:** the baseline proxy. Every request goes to the large model (`LARGE_MODEL`). This is the
large-model-only baseline that later savings (caching, routing, compression) are measured against. Every
request is logged with its tokens and its projected cost at Claude list prices.

## Quickstart

Needs Docker, [uv](https://docs.astral.sh/uv/), and Ollama with the models pulled
(`ollama pull llama3.2:3b`, `ollama pull llama3.2:1b`).

```bash
cp .env.example .env                    # no secrets needed
make up                                 # Redis + PostgreSQL
make db-migrate                         # create the tables
uv run tokensaver tenants create dev    # prints the API key once; store it
make run                                # gateway on http://localhost:8000
```

Point any OpenAI client at it. Only `base_url` and the key change:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="ts_...")
reply = client.chat.completions.create(
    model="ignored",  # the baseline always uses LARGE_MODEL
    messages=[{"role": "user", "content": "Where is my order?"}],
)
print(reply.choices[0].message.content)
```

Or with curl:

```bash
curl -s localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer ts_..." -H "Content-Type: application/json" \
  -d '{"messages": [{"role": "user", "content": "Hi"}], "stream": true}'
```

## Endpoints

| Endpoint | Auth | What it does |
|---|---|---|
| `POST /v1/chat/completions` | `Authorization: Bearer <key>` | OpenAI chat completions, non-streaming or SSE (`"stream": true`) |
| `GET /v1/usage` | `Authorization: Bearer <key>` | The caller's tokens and projected cost at Claude list prices, per UTC day (see [Usage and projected cost](#usage-and-projected-cost)) |
| `GET /healthz` | none | Checks Redis, PostgreSQL and Ollama. Returns 200 `{"status": "ok", ...}` or 503 `{"status": "degraded", ...}` |

How a chat request is handled:
- **Model:** the client's `model` is replaced by `LARGE_MODEL`. The response's `model` field names the model that
  answered.
- **Output cap:** `max_tokens` (or `max_completion_tokens`) is capped at `MAX_OUTPUT_TOKENS`. A request without
  one gets the cap.
- **Other parameters:** any other OpenAI parameter (`temperature`, `stop`, ...) is forwarded unchanged.
- **Deadline:** each request has `REQUEST_TIMEOUT_S` in total, including the retry and the whole stream.
- **Model loading:** if Ollama reports it is still loading (HTTP 503, or the connection is refused), the gateway
  waits `MODEL_LOADING_RETRY_DELAY_S` and retries once, but only before any output has been sent.
- **Streams:** a streaming response starts only once the first chunk exists, so early failures still get a real
  status code. A failure after that ends the stream with a final `data: {"error": ...}` event and no `[DONE]`.
- **Usage in streams:** as with OpenAI, the final usage-only chunk (empty `choices`) is sent only when the request
  sets `"stream_options": {"include_usage": true}`. The gateway always records usage itself.
- **Request id:** every response carries an `X-Request-ID` header, a new UUID per request. A client-supplied
  `X-Request-ID` is ignored and replaced. The same id is the `request_id` of the request's log row.
- **Spend guard:** every call to a paid provider passes one guard first, the retry included. While
  `MAX_SPEND_USD=0` it refuses with 503 `provider_disabled` before the provider is called, and the request is
  logged with status `refused`. Local Ollama models are never blocked.

## Errors

Every error uses OpenAI's shape, `{"error": {"message", "type", "param", "code"}}`, so OpenAI clients raise their
usual exception types.

| Status | `type` | `code` | When |
|---|---|---|---|
| 400 | `invalid_request_error` | null (`param` names the field) | the request body is invalid, or Ollama rejected it |
| 401 | `invalid_request_error` | `invalid_api_key` | the key is missing, unknown or revoked |
| 403 | `permission_error` | null | `GET /v1/usage?tenant=` names another tenant |
| 404 | `not_found_error` | null | unknown route |
| 500 | `server_error` | null | an unexpected gateway error (the response still has `X-Request-ID`) |
| 502 | `provider_error` | `upstream_<status>` | any other Ollama failure |
| 503 | `model_loading` | null | still loading after the single retry |
| 503 | `provider_disabled` | null | the spend guard refused a paid provider (`MAX_SPEND_USD=0`) |
| 504 | `timeout` | null | no answer within `REQUEST_TIMEOUT_S` |

## Usage and projected cost

This project spends no money: every cost below is a **projected cost at Claude list prices**. Token counts are
priced with `config/prices.yaml`, where each local model is priced as the Claude model it stands in for
(`PRICE_PROFILE`; `llama3.2:3b` stands in for `claude-sonnet-5-5`). The gateway refuses to start if
`LARGE_MODEL` has no stand-in or prices in the profile.

### Request log

Every authenticated chat request writes one row to the PostgreSQL `request_log` table, streamed or not. A request
rejected with 401 is not logged. No column holds message or completion text.

| Field | Meaning |
|---|---|
| `request_id` | the response's `X-Request-ID`; unique, so a request is never logged twice |
| `tenant_id`, `created_at`, `latency_ms` | who, when the request arrived (UTC), and how long it took in total |
| `model`, `stand_in_model`, `price_profile` | the local model, the Claude model it was priced as, and the price profile |
| `input_tokens`, `cached_input_tokens`, `output_tokens` | token counts |
| `usage_estimated` | `true` when the provider never reported usage (the client disconnected, the stream failed midway, or an answer came without a `usage` object): tokens are then ceil(characters / 3.5) of the messages and of the text the client received |
| `projected_cost_usd` | projected cost at Claude list prices; always 0 for a cache hit |
| `route`, `cache_hit`, `stream` | `large` / `small` / `cache`, whether the cache answered, and whether the client streamed |
| `status`, `error_type` | `ok`, `error`, `cancelled` (client disconnected) or `refused` (spend guard), plus the OpenAI error type the client got |

A failed write never fails the request: it is logged at ERROR level with the request id. A write that takes
longer than `USAGE_WRITE_TIMEOUT_S` is abandoned; its ERROR entry carries the request id and the unsaved usage,
and the `usage_write_timeouts_total` counter rises by one.

### `GET /v1/usage`

```bash
curl -s "localhost:8000/v1/usage?from=2026-12-14&to=2026-12-15" -H "Authorization: Bearer ts_..."
```

| Parameter | Default | Meaning |
|---|---|---|
| `from` | first day of the current UTC month | first UTC day, `YYYY-MM-DD`, inclusive |
| `to` | today (UTC) | last UTC day, inclusive; at most 366 days after `from` |
| `tenant` | the caller | optional; must name the caller's own tenant, otherwise 403 `permission_error` |

```json
{
  "object": "usage_report",
  "tenant": "dev",
  "from": "2026-12-14",
  "to": "2026-12-15",
  "timezone": "UTC",
  "cost_basis": "projected at Claude list prices",
  "currency": "USD",
  "days": [
    {"date": "2026-12-14", "requests": 2, "estimated_requests": 0, "input_tokens": 10,
     "cached_input_tokens": 0, "output_tokens": 3, "projected_cost_usd": 5e-05},
    {"date": "2026-12-15", "requests": 0, "estimated_requests": 0, "input_tokens": 0,
     "cached_input_tokens": 0, "output_tokens": 0, "projected_cost_usd": 0.0}
  ],
  "total": {"requests": 2, "estimated_requests": 0, "input_tokens": 10, "cached_input_tokens": 0,
            "output_tokens": 3, "projected_cost_usd": 5e-05}
}
```

Every day in the range is listed, with zeros on days without requests. An empty value (`?tenant=&from=&to=`)
counts as absent. A malformed date, `from` after `to`, or a
range over 366 days returns 400 `invalid_request_error` naming the parameter in `param`.

## Tenants

```bash
uv run tokensaver tenants create <name>   # new tenant; prints its key once
uv run tokensaver tenants revoke <name>   # the key stops working immediately
```

Keys are `ts_` plus 32 random bytes. Only their SHA-256 digest is stored, in the PostgreSQL `tenants` table.

## Configuration

All settings come from `.env` (see `.env.example`).

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL`, `REDIS_URL` | (required) | PostgreSQL and Redis from `make up` |
| `PROVIDER` | `ollama` | `ollama`, or `claude` (a stub that refuses to start while `MAX_SPEND_USD=0`) |
| `OLLAMA_BASE_URL` | (required) | Ollama's OpenAI-compatible API, e.g. `http://localhost:11434/v1` |
| `LARGE_MODEL` | (required) | the model every request is sent to |
| `MAX_OUTPUT_TOKENS` | `256` | output token cap |
| `MAX_SPEND_USD` | `0` | paid providers refuse to run while this is 0 |
| `PRICE_PROFILE` | (required) | the price profile in `PRICES_FILE` used for projected cost at Claude list prices |
| `PRICES_FILE` | `config/prices.yaml` | the price table |
| `USAGE_WRITE_TIMEOUT_S` | `2` | limit for one request-log write; must be greater than 0 and at most 5 (2 to 5 recommended) |
| `REQUEST_TIMEOUT_S` | `60` | whole-request deadline |
| `MODEL_LOADING_RETRY_DELAY_S` | `3` | wait before the single model-loading retry |
| `HEALTHZ_TIMEOUT_S` | `2` | per-check limit for `/healthz` |

## Development

```bash
make test         # unit + integration tests (needs `make up`; the provider is mocked)
make test-ollama  # smoke test against the real local model
make lint         # ruff check, ruff format --check, mypy
```

Every feature is an OpenSpec change in `openspec/changes/`. Each spec scenario has a test with the same name.

## Design decision
What went wrong - Streaming responses lost cost data when client disconnects. Recording usage in the stream's cleanup wasn't enough, because Starlette cancelled that cleanup too. I shielded the write with a timeout, forced deterministic generator cleanup, made recording idempotent, and covered both disconnect paths with tests.
When a user closes the connection mid-stream, the web server (Uvicorn) and the framework (Starlette) clean up, and how they do it depends on a version setting (ASGI 2.3 vs 2.4)
