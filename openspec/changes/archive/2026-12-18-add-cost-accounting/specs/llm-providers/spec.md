# Spec Delta: llm-providers

## ADDED Requirements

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
