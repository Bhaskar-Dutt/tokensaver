# Spec Delta: cost-accounting

## ADDED Requirements

### Requirement: Fixed answers cost nothing
A chat completion the gateway answers or refuses without calling the provider SHALL be logged with route `fixed`:
fixed answers from `live-account-context`, and customer-signature rejections. Such a row MUST hold zero input,
cached-prefix, cache-write and output tokens, no prefix hash, cache hit false, usage estimated false and a
projected cost of exactly 0. Its model column names `LARGE_MODEL`, the model the request would have used.

#### Scenario: A fixed answer is logged at zero cost
- **GIVEN** profile `claude-list-2026-12` and `LARGE_MODEL=llama3.2:3b`
- **WHEN** a live request without a customer gets the sign-in answer
- **THEN** its one row has route `fixed`, cache hit false, status `ok`, all token counts 0, no prefix hash and projected cost 0

#### Scenario: A customer-signature rejection is logged at zero cost
- **GIVEN** customer signing enabled
- **WHEN** a request with a wrong customer signature is rejected with 401
- **THEN** its one row has route `fixed`, status `refused`, error type `invalid_customer_signature`, all token counts 0 and projected cost 0

### Requirement: Account outcome and customer hash in the log row
Each request-log row SHALL hold `account_outcome`: `answered`, `signed_out`, `sign_in`, `not_found`, `no_records` or
`unavailable` for a live request, and empty for a static or rejected request. It MUST also hold `customer_hash` when the request
had a verified customer, else empty. Rows written before this change keep both empty.

#### Scenario: A signed live answer logs its outcome and customer hash
- **GIVEN** a request signed for `C-0001` by tenant `acme`, classified live and answered by the provider from account data
- **WHEN** it is recorded
- **THEN** its row has route `large`, `account_outcome` `answered` and `customer_hash` equal to the hex HMAC-SHA256 of `<acme's id>:C-0001` under `CUSTOMER_ID_HASH_SALT`
- **AND** no column holds `C-0001`

#### Scenario: A static request logs no outcome
- **GIVEN** a request classified static with no customer headers
- **WHEN** it is recorded
- **THEN** its row has empty `account_outcome` and empty `customer_hash`
