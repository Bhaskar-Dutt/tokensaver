# Spec Delta: prompt-caching

## MODIFIED Requirements

### Requirement: Stable prefix layout
The gateway SHALL send every prompt as a stable prefix, then the variable part. The stable prefix is the
request's tool definitions, its leading system and developer messages, then the gateway's context block when
supplied. Anything the gateway adds that varies per request MUST come after it: customer-specific data (one
customer's orders, payments, refunds, invoices or account) MUST go just before the last user message. The gateway
MUST NOT reorder the client's messages.

#### Scenario: Context block is placed between the system prompt and the conversation
- **GIVEN** a request whose messages are a system message `S` and a user message `U`, and a gateway context block `C`
- **WHEN** the gateway builds the prompt for the provider
- **THEN** the provider receives the messages in the order `S`, then `C` as a system message, then `U`
- **AND** the stable prefix is `S` followed by `C`

#### Scenario: Client messages are never reordered
- **GIVEN** a request whose messages are system `A`, user `U1`, system `B` and user `U2`, in that order
- **WHEN** the gateway builds the prompt for the provider
- **THEN** the provider receives the messages in the same order
- **AND** the stable prefix is only system `A`

#### Scenario: Customer data does not change the prefix hash
- **GIVEN** a request whose messages are system `S`, user `U1`, assistant `A1` and user `U2`, and a customer-data block `D` for customer `C-0001` from the mock account service
- **WHEN** the gateway builds the prompt once with `D` and once without it
- **THEN** both prompts have the same stable prefix and the same prefix hash
- **AND** the prompt with `D` sends `S`, `U1`, `A1`, then `D` as a system message, then `U2`
