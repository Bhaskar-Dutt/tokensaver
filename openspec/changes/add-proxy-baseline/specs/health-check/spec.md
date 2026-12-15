# Spec Delta: health-check

## Purpose

A single unauthenticated endpoint that tells an operator, a load balancer or a load test whether the gateway can
serve traffic: Redis, PostgreSQL and the Ollama model it depends on are all reachable.

## ADDED Requirements

### Requirement: Dependency health endpoint
`GET /healthz` SHALL need no API key and SHALL check Redis (PING), PostgreSQL (`SELECT 1`) and Ollama (model list
contains `LARGE_MODEL`) concurrently, each bounded by `HEALTHZ_TIMEOUT_S`. It MUST return 200 when all pass and 503
otherwise, with body `{"status": "ok"|"degraded", "checks": {"redis": ..., "postgres": ..., "ollama": ...}}`.

#### Scenario: All dependencies healthy returns 200
- **GIVEN** Redis, PostgreSQL and Ollama all answer, and Ollama lists `LARGE_MODEL`
- **WHEN** a client calls `GET /healthz` without an `Authorization` header
- **THEN** the response status is 200
- **AND** the body is `{"status": "ok", "checks": {"redis": "ok", "postgres": "ok", "ollama": "ok"}}`

#### Scenario: A failing dependency returns 503
- **GIVEN** Redis refuses connections while PostgreSQL and Ollama are healthy
- **WHEN** a client calls `GET /healthz`
- **THEN** the response status is 503 and `status` is `degraded`
- **AND** `checks.redis` starts with `error:` while `checks.postgres` and `checks.ollama` are `ok`

#### Scenario: Ollama without the large model is unhealthy
- **GIVEN** Ollama answers but its model list does not contain `LARGE_MODEL`
- **WHEN** a client calls `GET /healthz`
- **THEN** the response status is 503
- **AND** `checks.ollama` is `error: model llama3.2:3b not pulled` (naming the configured model)

#### Scenario: Slow dependency is reported as a timeout
- **GIVEN** `HEALTHZ_TIMEOUT_S=1` and a PostgreSQL check that takes longer than 1 second
- **WHEN** a client calls `GET /healthz`
- **THEN** the response arrives in under 2 seconds with status 503
- **AND** `checks.postgres` is `error: timeout`
