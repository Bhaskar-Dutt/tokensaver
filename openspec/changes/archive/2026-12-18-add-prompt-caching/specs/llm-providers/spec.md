# Spec Delta: llm-providers

## ADDED Requirements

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
