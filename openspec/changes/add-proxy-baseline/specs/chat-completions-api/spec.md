# Spec Delta: chat-completions-api

## Purpose

An OpenAI-compatible `POST /v1/chat/completions` endpoint that lets any OpenAI client talk to TokenSaver unchanged
apart from its base URL. In this baseline every request goes to the large model.

## ADDED Requirements

### Requirement: Non-streaming chat completion
The gateway SHALL accept an OpenAI chat completions request at `POST /v1/chat/completions` from an authenticated
tenant, send it to the configured provider, and return the result as an OpenAI `chat.completion` object with
status 200, including the provider's `usage` token counts.

#### Scenario: Valid key gets a completion
- **GIVEN** a tenant with an active API key and a provider that answers "Hello"
- **WHEN** the tenant posts `{"messages": [{"role": "user", "content": "Hi"}]}` with `stream` unset
- **THEN** the response status is 200 and the body is a `chat.completion` whose first choice's message content is
  "Hello"
- **AND** the body includes `usage.prompt_tokens`, `usage.completion_tokens` and `usage.total_tokens` from the
  provider

### Requirement: Forward every request to the large model
The gateway MUST send every request to the model named by the `LARGE_MODEL` setting, whatever `model` value the
client sends, and the response `model` field MUST name the model that actually answered.

#### Scenario: Client model name is replaced by the large model
- **GIVEN** `LARGE_MODEL=llama3.2:3b`
- **WHEN** a tenant posts a request with `"model": "gpt-4o"`
- **THEN** the provider receives the request with model `llama3.2:3b`
- **AND** the response `model` field is `llama3.2:3b`

### Requirement: Streaming responses as Server-Sent Events
When the request sets `"stream": true`, the gateway SHALL relay each provider chunk to the client as soon as it
arrives, as a Server-Sent Event `data: <chat.completion.chunk JSON>`, with content type `text/event-stream`, and
SHALL end the stream with `data: [DONE]`. A usage-only chunk (empty `choices`) MUST be forwarded only when the
request sets `stream_options.include_usage` to true, as OpenAI does; the gateway SHALL record the usage either way.

#### Scenario: Streaming response is relayed as SSE chunks
- **GIVEN** a tenant with an active API key and a provider that streams the chunks "Hel", "lo"
- **WHEN** the tenant posts a request with `"stream": true`
- **THEN** the response has content type `text/event-stream`
- **AND** the body is two `data:` events carrying `chat.completion.chunk` objects with deltas "Hel" and "lo", in
  that order, followed by `data: [DONE]`

#### Scenario: Usage chunk is withheld when the client did not ask for it
- **GIVEN** a provider that streams "Hel", "lo" and then a usage-only chunk (empty `choices`, 7 prompt and 2
  completion tokens)
- **WHEN** a tenant posts a request with `"stream": true` and no `stream_options`
- **THEN** every `data:` event before `data: [DONE]` has a non-empty `choices` list
- **AND** the gateway records usage of 7 prompt and 2 completion tokens for the request

#### Scenario: Usage chunk is forwarded when the client asks for it
- **GIVEN** a provider that streams "Hel", "lo" and then a usage-only chunk
- **WHEN** a tenant posts a request with `"stream": true` and `"stream_options": {"include_usage": true}`
- **THEN** the last event before `data: [DONE]` is the usage chunk, with empty `choices` and its `usage` counts

### Requirement: Output token cap
The gateway MUST cap the output length at the `MAX_OUTPUT_TOKENS` setting: a missing `max_tokens` (or
`max_completion_tokens`) becomes the cap, and a larger value is lowered to the cap.

#### Scenario: max_tokens above the cap is lowered
- **GIVEN** `MAX_OUTPUT_TOKENS=256`
- **WHEN** a tenant posts a request with `"max_tokens": 4000`
- **THEN** the provider receives `max_tokens` 256

#### Scenario: Missing max_tokens defaults to the cap
- **GIVEN** `MAX_OUTPUT_TOKENS=256`
- **WHEN** a tenant posts a request without `max_tokens` or `max_completion_tokens`
- **THEN** the provider receives `max_tokens` 256

### Requirement: OpenAI-style error bodies
Every error response from the gateway MUST have the body
`{"error": {"message": str, "type": str, "param": str|null, "code": str|null}}`. An invalid request body MUST
return 400 `invalid_request_error`, an upstream 400 MUST return 400 with the upstream message, and any other
provider failure MUST return 502 with type `provider_error`.

#### Scenario: Provider error is mapped to an OpenAI-style error body
- **GIVEN** a provider that fails with an upstream HTTP 500 "llama runner process has terminated"
- **WHEN** a tenant posts a valid non-streaming request
- **THEN** the response status is 502
- **AND** the body is `{"error": {"message": ..., "type": "provider_error", "param": null, "code": "upstream_500"}}`

#### Scenario: Upstream bad request is passed through as 400
- **GIVEN** a provider that rejects the request with an upstream HTTP 400 "invalid temperature"
- **WHEN** a tenant posts the request
- **THEN** the response status is 400 and the error type is `invalid_request_error` with message
  "invalid temperature"

#### Scenario: Invalid request body is rejected in OpenAI format
- **GIVEN** a tenant with an active API key
- **WHEN** the tenant posts `{"messages": []}`
- **THEN** the response status is 400, the error type is `invalid_request_error` and `param` is `messages`
- **AND** the provider is not called

### Requirement: Request timeout
The gateway MUST stop waiting for the provider after `REQUEST_TIMEOUT_S` seconds. Before any response bytes are
sent, it MUST return 504 with error type `timeout`. Once streaming has started, it MUST send a final SSE event
`data: {"error": {...type "timeout"...}}` and close the stream without `[DONE]`.

#### Scenario: Request timeout returns 504
- **GIVEN** `REQUEST_TIMEOUT_S=1` and a provider that does not answer within 1 second
- **WHEN** a tenant posts a non-streaming request
- **THEN** the response status is 504 and the error type is `timeout`

#### Scenario: Timeout during a stream ends it with an error event
- **GIVEN** `REQUEST_TIMEOUT_S=1` and a provider that streams one chunk and then stalls
- **WHEN** a tenant posts a request with `"stream": true`
- **THEN** the client receives the first chunk, then an SSE event whose JSON has `error.type` `timeout`
- **AND** the stream closes without `data: [DONE]`

### Requirement: Retry once while the model is loading
When the provider reports that the model is still loading, the gateway SHALL wait `MODEL_LOADING_RETRY_DELAY_S`
seconds and retry exactly once, and only if no bytes have yet been sent to the client. If the retry also fails
as loading, the gateway MUST return 503 with error type `model_loading`.

#### Scenario: Model still loading is retried once and succeeds
- **GIVEN** a provider that reports "model loading" on the first call and answers "Hello" on the second
- **WHEN** a tenant posts a request
- **THEN** the response status is 200 with content "Hello"
- **AND** the provider was called exactly twice

#### Scenario: Model still loading after the retry returns 503
- **GIVEN** a provider that reports "model loading" on every call
- **WHEN** a tenant posts a request
- **THEN** the response status is 503 and the error type is `model_loading`
- **AND** the provider was called exactly twice

### Requirement: Drop-in compatibility with the official openai client
The official `openai` Python client MUST work against the gateway, for non-streaming and streaming calls, with only
`base_url` (and the tenant's key as `api_key`) changed from its defaults.

#### Scenario: Official openai client works with only base_url changed
- **GIVEN** the gateway running under uvicorn on a local port, with a mocked provider and a tenant key
- **WHEN** `openai.OpenAI(base_url="http://127.0.0.1:<port>/v1", api_key=<key>)` calls
  `chat.completions.create` once with `stream=False` and once with `stream=True`
- **THEN** the first call returns a parsed `ChatCompletion` with the mocked content
- **AND** the second call yields parsed `ChatCompletionChunk` objects whose deltas join to the mocked content

#### Scenario: Official openai client works against the local Ollama model
- **GIVEN** Ollama running with `LARGE_MODEL` pulled, and the test selected with the `ollama` marker
- **WHEN** the official `openai` client sends "Say hello in five words." through the gateway
- **THEN** it returns a non-empty `ChatCompletion` whose `model` is `LARGE_MODEL` and whose `usage.total_tokens`
  is greater than 0
