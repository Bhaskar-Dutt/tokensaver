# TokenSaver

An OpenAI-compatible gateway that sits between a customer-support chatbot and its LLM provider, built to cut LLM
cost without losing answer quality. It runs entirely on local models through Ollama and spends no money. See
`CLAUDE.md` for the project rules and `openspec/` for the specs.

**Current state:** the baseline proxy. Every request goes to the large model (`LARGE_MODEL`). This is the
large-model-only baseline that later savings (caching, routing, compression) are measured against.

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

## Errors

Every error uses OpenAI's shape, `{"error": {"message", "type", "param", "code"}}`, so OpenAI clients raise their
usual exception types.

| Status | `type` | `code` | When |
|---|---|---|---|
| 400 | `invalid_request_error` | null (`param` names the field) | the request body is invalid, or Ollama rejected it |
| 401 | `invalid_request_error` | `invalid_api_key` | the key is missing, unknown or revoked |
| 404 | `not_found_error` | null | unknown route |
| 502 | `provider_error` | `upstream_<status>` | any other Ollama failure |
| 503 | `model_loading` | null | still loading after the single retry |
| 504 | `timeout` | null | no answer within `REQUEST_TIMEOUT_S` |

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
