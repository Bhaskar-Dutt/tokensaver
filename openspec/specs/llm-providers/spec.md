# llm-providers Specification

## Purpose

One interface for every LLM backend, so the gateway, router and cache never depend on a specific vendor. Ollama is
the default adapter; paid adapters exist only behind the zero-spend guard.

## Requirements

### Requirement: Provider interface
Every provider SHALL implement one interface with `chat` (one request, one completion), `stream` (an async iterator
of completion chunks) and `count_tokens` (an estimate for a list of messages). The gateway MUST use only this
interface, choosing the adapter by the `PROVIDER` setting.

#### Scenario: Ollama provider is selected by the PROVIDER setting
- **GIVEN** `PROVIDER=ollama`
- **WHEN** the gateway app starts
- **THEN** the provider it uses is the Ollama adapter

### Requirement: Ollama adapter
The Ollama adapter SHALL call Ollama's OpenAI-compatible API at `OLLAMA_BASE_URL` through the `openai` SDK, with the
SDK's own retries turned off, so each `chat` or `stream` call makes exactly one upstream request. It MUST convert
SDK failures into provider errors: timeout, model loading, bad request, and other upstream errors.

#### Scenario: Ollama adapter sends chat to OLLAMA_BASE_URL
- **GIVEN** `OLLAMA_BASE_URL=http://ollama.test/v1` and an upstream mock that answers with a completion
- **WHEN** the adapter's `chat` is called with model `llama3.2:3b`
- **THEN** exactly one `POST http://ollama.test/v1/chat/completions` is made with that model
- **AND** the adapter returns the completion with its `usage`

#### Scenario: Ollama adapter streams chunks with usage
- **GIVEN** an upstream mock that streams two chunks and a final usage chunk
- **WHEN** the adapter's `stream` is called
- **THEN** it yields the two content chunks in order and then the usage chunk
- **AND** the upstream request asked for `stream_options.include_usage`

#### Scenario: Ollama adapter maps upstream 503 to model loading
- **GIVEN** an upstream mock that answers HTTP 503
- **WHEN** the adapter's `chat` is called
- **THEN** it raises the model-loading provider error after exactly one upstream request

#### Scenario: Ollama adapter maps a slow upstream to a provider timeout
- **GIVEN** an upstream mock that does not answer before the adapter's timeout
- **WHEN** the adapter's `chat` is called
- **THEN** it raises the timeout provider error

### Requirement: Pre-call token estimate
`count_tokens` SHALL return ceil(ceil(C / 3.5) × 1.2), where C is the total number of characters across all
message contents. This estimate is for budget reservations only, never for projected cost.

#### Scenario: Token estimate uses characters over 3.5 plus 20 percent
- **GIVEN** messages whose contents total 350 characters
- **WHEN** `count_tokens` is called
- **THEN** it returns 120

### Requirement: Paid providers refuse while spending is disabled
A paid provider adapter MUST refuse to be created, and MUST refuse every call, while `MAX_SPEND_USD` is 0. It MUST
NOT open a network connection when refusing.

#### Scenario: Paid provider refuses to start at zero spend
- **GIVEN** `PROVIDER=claude` and `MAX_SPEND_USD=0`
- **WHEN** the gateway app starts
- **THEN** startup fails with a "paid providers are disabled while MAX_SPEND_USD=0" error
- **AND** no network connection is opened

#### Scenario: Paid provider refuses calls at zero spend
- **GIVEN** a Claude adapter instance and `MAX_SPEND_USD=0`
- **WHEN** its `chat` or `stream` is called
- **THEN** it raises the paid-provider-disabled error
- **AND** no network connection is opened

### Requirement: Spend guard before every paid call
Every provider SHALL declare whether its calls cost money. Before every call to a paid provider, retries
included, the gateway MUST check one shared spend guard, and while `MAX_SPEND_USD` is 0 MUST refuse with 503 and
an OpenAI-style `provider_disabled` error without calling the provider. The guard MUST NOT refuse a provider that
does not cost money.

#### Scenario: Spend guard blocks a paid call
- **GIVEN** tenant `dev`, `MAX_SPEND_USD=0`, and a provider that declares itself paid and counts its calls
- **WHEN** `dev` sends a non-streaming chat completion request
- **THEN** the response status is 503 with an OpenAI-style error body of type `provider_disabled`
- **AND** the provider was called 0 times
- **AND** one log row exists with status `refused`, error type `provider_disabled`, zero tokens and projected cost 0

#### Scenario: Spend guard blocks a paid stream
- **GIVEN** tenant `dev`, `MAX_SPEND_USD=0`, and a provider that declares itself paid and counts its calls
- **WHEN** `dev` sends a streaming chat completion request
- **THEN** the response status is 503 with an OpenAI-style error body of type `provider_disabled`, sent before any stream event
- **AND** the provider was called 0 times

#### Scenario: Local provider is not blocked at zero spend
- **GIVEN** tenant `dev`, `MAX_SPEND_USD=0`, and the Ollama provider, which declares itself not paid
- **WHEN** `dev` sends a chat completion request
- **THEN** the spend guard lets the call through and the response status is 200

### Requirement: Ollama keeps the model loaded
Every call the Ollama adapter makes SHALL ask Ollama to keep the model loaded for `OLLAMA_KEEP_ALIVE` after the
call (default `30m`), including prefix-only counting calls. A `keep_alive` value sent by the client MUST be
replaced by this setting. A value that is not an Ollama duration MUST stop the gateway at startup.

#### Scenario: Ollama calls keep the model loaded
- **GIVEN** the Ollama adapter with `OLLAMA_KEEP_ALIVE=30m`
- **WHEN** it sends a chat request and a streaming request to Ollama
- **THEN** both upstream requests carry `keep_alive` `30m`

#### Scenario: Client keep-alive is replaced by the gateway setting
- **GIVEN** tenant `dev`, the Ollama adapter with `OLLAMA_KEEP_ALIVE=30m`, and a request that sets `keep_alive` to `-1`
- **WHEN** `dev` sends the request
- **THEN** the upstream request carries `keep_alive` `30m`

#### Scenario: Invalid keep-alive is rejected at startup
- **GIVEN** `OLLAMA_KEEP_ALIVE=soon`
- **WHEN** the gateway app starts
- **THEN** startup fails with an error naming `OLLAMA_KEEP_ALIVE`
