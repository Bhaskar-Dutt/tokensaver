# Spec Delta: live-data-bypass

## MODIFIED Requirements

### Requirement: Live requests bypass response caches
A live request SHALL NOT be read from or written to any response cache, whether the provider answers it or the
gateway gives a fixed answer (`live-account-context`). A static, non-streaming request MUST be looked up in the
response cache and answered from it on a hit; on a miss its successful answer MUST be stored. Streaming requests
MUST NOT use a response cache. The projected prompt cache is not a response cache.

#### Scenario: Live query bypasses cache
- **GIVEN** a response cache that holds an answer for "where is my order", a model that classifies it live, and a request signed for a verified customer
- **WHEN** the request is sent without streaming
- **THEN** the response cache is neither read nor written, and the answer comes from the provider with route `large`

#### Scenario: A fixed live answer bypasses cache
- **GIVEN** a response cache that holds an answer for "where is my order O-000012", which the identifier rule decides live
- **WHEN** the request is sent with no customer headers, without streaming
- **THEN** the response cache is neither read nor written, and the answer is the sign-in text with route `fixed`

#### Scenario: A static query uses the response cache
- **GIVEN** a model that classifies "what is your refund policy" static, and an empty response cache
- **WHEN** the request is sent twice without streaming
- **THEN** the first answer comes from the provider and is stored in the response cache
- **AND** the second is answered from the response cache with route `cache`, and the provider is called once in total
