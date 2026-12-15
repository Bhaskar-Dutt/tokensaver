# Tasks: add-proxy-baseline

## 1. Setup

- [x] 1.1 Add the dependencies with `uv add "sqlalchemy[asyncio]" alembic` and verify that
      `uv run python -c "import sqlalchemy.ext.asyncio, alembic"` succeeds (it fails today: no `greenlet`)
- [x] 1.2 In `pyproject.toml`, register the `db` and `ollama` pytest markers and set `addopts = "-m 'not ollama'"`.
      In the Makefile, add `db-migrate` (`uv run alembic upgrade head`) and `test-ollama` (`uv run pytest -m ollama`).
      Verify that `uv run pytest --markers` lists both markers and that `make test` still passes
- [x] 1.3 Create `src/tokensaver/settings.py`: a `Settings(BaseSettings)` reading `.env`, with every variable named in
      proposal.md's Impact and the three new ones (`REQUEST_TIMEOUT_S=60`, `MODEL_LOADING_RETRY_DELAY_S=3`,
      `HEALTHZ_TIMEOUT_S=2`), plus a cached `get_settings()`. Add the new variables to `.env.example` with comments.
      Verify with `tests/test_settings.py`, which checks that the defaults load from `.env.example` values and that
      `MAX_SPEND_USD` rejects negative numbers

## 2. Providers (spec: llm-providers)

- [x] 2.1 Create `src/tokensaver/providers/` with the `Provider` ABC (`chat`, `stream`, `count_tokens`), the
      `ChatCompletionRequest` model (`extra="allow"`) and the provider error hierarchy (`ProviderTimeout`,
      `ModelLoading`, `ProviderBadRequest`, `ProviderUpstreamError`, `PaidProviderDisabled`). Verify with mypy via
      `make lint`
- [x] 2.2 Implement the `count_tokens` estimate ceil(ceil(C / 3.5) × 1.2) as one shared function. Verify with
      `test_token_estimate_uses_characters_over_3_5_plus_20_percent`
- [x] 2.3 Implement `OllamaProvider` (`openai.AsyncOpenAI` with `max_retries=0`, injectable `http_client`,
      `stream_options.include_usage`) and the SDK-to-provider error mapping from design.md decision 3. Verify these
      tests pass, all using `httpx2.MockTransport` and asserting the upstream request count:
      `test_ollama_adapter_sends_chat_to_ollama_base_url`, `test_ollama_adapter_streams_chunks_with_usage`,
      `test_ollama_adapter_maps_upstream_503_to_model_loading`,
      `test_ollama_adapter_maps_a_slow_upstream_to_a_provider_timeout`
- [x] 2.4 Implement the `ClaudeProvider` stub: it raises `PaidProviderDisabled` in its constructor and in every
      method while `MAX_SPEND_USD == 0`, and imports no paid SDK. Add `build_provider(settings)` to select an adapter
      by `PROVIDER`. Verify `test_paid_provider_refuses_calls_at_zero_spend` passes, using a guard that fails the
      test on any socket connect
- [x] 2.5 Add `tests/fakes.py` with `FakeProvider` (scripted replies, chunks, errors and delays; records calls) for
      groups 4 to 6, and verify it type-checks under `make lint`

## 3. Tenants and database (spec: tenant-auth)

- [x] 3.1 Create `src/tokensaver/db.py` (async engine and session factory from `DATABASE_URL`) and
      `src/tokensaver/tenants/models.py` (the `tenants` table from design.md decision 8). Initialise Alembic in
      `migrations/` and write the first migration. Verify that `make db-migrate` creates the table, and that
      `uv run alembic downgrade base` followed by `make db-migrate` works
- [x] 3.2 Implement the `TenantStore` protocol, `PostgresTenantStore` (`create`, `get_active`, `revoke`) and
      `InMemoryTenantStore` (in `tests/fakes.py`), plus `hash_key` / `generate_key`. Add a session-scoped `db`
      fixture that creates, migrates and drops `tokensaver_test`, and fails with "PostgreSQL not reachable: run
      `make up`" when Postgres is down. Verify `test_created_key_is_stored_only_as_a_hash` passes
- [x] 3.3 Replace the `tokensaver:main` stub with the argparse CLI `tokensaver tenants create|revoke <name>`. Verify
      that `test_creating_a_tenant_prints_its_key_once` and `test_revoking_a_tenant_disables_its_key` pass, both
      marked `db`

## 4. Gateway: chat completions (specs: chat-completions-api, tenant-auth, llm-providers)

- [x] 4.1 Create `src/tokensaver/gateway/app.py` with `create_app(...)` (the lifespan builds the provider, the
      engine and the tenant store when they are not injected) and the module-level `app`. Verify
      `test_ollama_provider_is_selected_by_the_provider_setting` and
      `test_paid_provider_refuses_to_start_at_zero_spend` pass
- [x] 4.2 Add the OpenAI-style error handlers (`RequestValidationError`, auth, and each provider error, per design.md
      decision 7) and the bearer-key auth dependency that sets `request.state.tenant`. Verify these pass:
      `test_valid_key_is_accepted`, `test_unknown_key_is_rejected_with_401`,
      `test_missing_authorization_header_is_rejected_with_401`, `test_revoked_key_is_rejected_with_401`,
      `test_invalid_request_body_is_rejected_in_openai_format`
- [x] 4.3 Implement the non-streaming `POST /v1/chat/completions`: the `LARGE_MODEL` override, the
      `MAX_OUTPUT_TOKENS` cap, the `REQUEST_TIMEOUT_S` deadline, and the single `ModelLoading` retry after
      `MODEL_LOADING_RETRY_DELAY_S`. Verify these pass: `test_valid_key_gets_a_completion`,
      `test_client_model_name_is_replaced_by_the_large_model`, `test_max_tokens_above_the_cap_is_lowered`,
      `test_missing_max_tokens_defaults_to_the_cap`, `test_provider_error_is_mapped_to_an_openai_style_error_body`,
      `test_upstream_bad_request_is_passed_through_as_400`, `test_request_timeout_returns_504`,
      `test_model_still_loading_is_retried_once_and_succeeds`,
      `test_model_still_loading_after_the_retry_returns_503`
- [x] 4.4 Implement streaming: peek the first chunk (with the retry and the deadline) before returning
      `StreamingResponse`; write chunks as `data:` events, end with `data: [DONE]`, send an error event on a
      mid-stream failure, and close the upstream iterator on client disconnect. Verify these pass:
      `test_streaming_response_is_relayed_as_sse_chunks`,
      `test_timeout_during_a_stream_ends_it_with_an_error_event`

## 5. Health check (spec: health-check)

- [x] 5.1 Implement the Redis, PostgreSQL and Ollama (`GET /models`, `LARGE_MODEL` listed) checks and
      `GET /healthz` (no auth, concurrent checks, each bounded by `HEALTHZ_TIMEOUT_S`). Verify these pass:
      `test_all_dependencies_healthy_returns_200`, `test_a_failing_dependency_returns_503`,
      `test_ollama_without_the_large_model_is_unhealthy`, `test_slow_dependency_is_reported_as_a_timeout`
- [x] 5.2 With `make up` running and Ollama serving, start `make run` and verify that `curl -s localhost:8000/healthz`
      returns 200 with all three checks `ok`

## 6. Acceptance: official openai client

- [x] 6.1 Add a fixture that runs the app under uvicorn in a background thread on `127.0.0.1:<free port>`, with
      `FakeProvider` and `InMemoryTenantStore`. Verify that
      `test_official_openai_client_works_with_only_base_url_changed` passes (non-streaming and streaming, with the
      client built from `base_url` and `api_key` only)
- [x] 6.2 Add `test_official_openai_client_works_against_the_local_ollama_model`, marked `ollama`. Verify that
      `make test` deselects it and that `make test-ollama` passes against the local `llama3.2:3b`
- [x] 6.3 Manually run `uv run tokensaver tenants create dev` and then `make run`, then send one streaming and one
      non-streaming request with the official openai client through the gateway. Verify that `ollama ps` shows only
      `LARGE_MODEL` loaded afterwards

## 7. Verify findings (from openspec-verify-change)

- [x] 7.1 W1: forward a usage-only stream chunk (empty `choices`) only when the client sent
      `stream_options.include_usage: true`. Record usage on `request.state.usage` for streaming and non-streaming
      requests. Make `FakeProvider` end every stream with a usage-only chunk, as Ollama does. Verify these pass:
      `test_usage_chunk_is_withheld_when_the_client_did_not_ask_for_it` and
      `test_usage_chunk_is_forwarded_when_the_client_asks_for_it`. All earlier streaming and openai-client tests
      must still pass, and the acceptance test now reads `chunk.choices[0]` on every chunk
- [x] 7.2 W2: the tenant-auth requirement now covers only `POST /v1/chat/completions` (spec wording only). Verify
      that the four auth scenario tests pass unchanged
- [x] 7.3 S1: a failed health check reports `error: <str(exc) or type(exc).__name__>`. Verify that
      `test_health_error_without_a_message_reports_its_type` passes
- [x] 7.4 S2: `create_app(settings=None, ...)` calls `get_settings()` only when it runs; remove the module-level
      `app`; `make run` uses `uvicorn --factory tokensaver.gateway.app:create_app`. Verify that
      `test_importing_the_gateway_needs_no_env` passes (it imports the module in a subprocess with an empty
      environment) and that `make run` serves `/healthz` with status 200
- [x] 7.5 S3: verify that `test_cancelled_stream_closes_the_provider_stream` passes: a client cancels a stream after
      the first chunk, and `FakeProvider` reports its stream closed
- [x] 7.6 S4: `make lint` runs `mypy src tests`. Fix every new error and verify that `make lint` passes

## 8. Done

- [x] 8.1 Tests pass: `make test` (with `make up` running) passes, and every scenario in this change's four delta
      specs has a test of the same name (check with `grep -c "def test_"` against the scenario list)
- [x] 8.2 `make lint` passes (ruff check, ruff format --check, mypy)
- [x] 8.3 Evals for this change pass: this change defines no evals (the eval harness arrives in
      `add-eval-harness`); its acceptance checks are the scenario tests above. Verify that no scenario in the delta
      specs names an eval id
- [x] 8.4 Docs updated, verified by following the README quickstart from scratch:
      - README.md: what the gateway does, the quickstart (`make up`, `make db-migrate`,
        `uv run tokensaver tenants create dev`, `make run`, an openai-client example), and the `/healthz` and
        error-code table
      - CLAUDE.md: the `## Commands` line gains `make db-migrate` and `make test-ollama`
      - .env.example: the three new variables

## Workflow follow-up

- After human review of the implementation, run `openspec validate add-proxy-baseline --strict` and archive the
  change.
- `add-cost-accounting` starts from `Provider.count_tokens` and the `usage` passed through by this change.
