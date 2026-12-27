# Spec Delta: live-account-context

## Purpose

Answers live requests (one customer's own orders, refunds, invoices and payments) from that verified customer's
records and from nothing else. Each prompt holds only the records the question needs. Account data never reaches
a cache or a log, and nobody can learn about another customer's records.

## ADDED Requirements

### Requirement: Fixed answer texts
The gateway SHALL send these fixed answers word for word:
- sign-in: "Please sign in to see your account details.";
- not found: "I can't find that on your account.";
- unavailable: "Sorry, I can't reach your account details right now. Please try again in a few minutes.".

A fixed answer MUST make no provider call and no prompt-cache projection. It comes as a `chat.completion` with
zero usage, or, for a streaming request, as SSE content and stop chunks ending with `data: [DONE]`.

#### Scenario: A fixed answer streams as SSE
- **GIVEN** a request decided live by the identifier rule with no customer headers and `"stream": true`
- **WHEN** it is sent as a chat completion
- **THEN** the response is `text/event-stream` whose content chunks join to the sign-in text, followed by a chunk with finish reason `stop` and `data: [DONE]`
- **AND** the provider is not called

### Requirement: Sign-in answer for a live request without a customer
A request whose live decision came from the identifier rule (it names an identifier, such as an order, invoice or
tracking number), and that has no verified customer, SHALL get the sign-in fixed answer. The account service MUST NOT be called, and the row
MUST show a projected cost of 0. A live decision from the classifier MUST NOT by itself give the sign-in answer:
the classifier flags many general questions live, and those still deserve an answer.

#### Scenario: Missing customer on a live query
- **GIVEN** customer signing enabled and the user message "where is my refund R-000003", decided live with reason `identifier`
- **WHEN** it is sent with no customer headers, without streaming
- **THEN** the answer is the sign-in text with zero usage
- **AND** neither the account service nor the provider is called, and the row has route `fixed`, `account_outcome` `sign_in` and projected cost 0

#### Scenario: An identifier without a customer gets the sign-in answer
- **GIVEN** the user message "what's the status of order O-000012" and no customer headers
- **WHEN** it is sent as a chat completion
- **THEN** the answer is the sign-in text, and neither the account service nor the provider is called

### Requirement: No account facts without account data
A live request decided by the classifier, the fail-safe rule or the `non_english` rule, with no verified customer,
SHALL be answered by the provider with a fixed gateway instruction just before the last user message. The instruction MUST
forbid stating any specific order, refund, payment, invoice or account fact and MUST suggest signing in for account
questions. No account data is added.

#### Scenario: A classified live request without a customer is told to state no account facts
- **GIVEN** a classifier that decides "What is your refund policy?" live with reason `classified`
- **WHEN** it is sent with no customer headers
- **THEN** the provider is called once with the no-account-facts instruction just before the last user message, the account service is not called, and the row has `account_outcome` `signed_out`

#### Scenario: A fail-safe live request without a customer is told to state no account facts
- **GIVEN** a classifier that fails safe (`model_missing`) and the user message "where is my refund"
- **WHEN** it is sent with no customer headers
- **THEN** the provider is called once, and its prompt holds, as a system message just before the last user message, the instruction forbidding specific order, refund, payment, invoice or account facts and suggesting sign-in
- **AND** the prompt holds no account record, the stable prefix hash equals that of the same request without the instruction, and the row has `account_outcome` `signed_out`

#### Scenario: A non-English live request without a customer is told to state no account facts
- **GIVEN** the user message "Pourquoi ma commande n'est pas arrivée ?" and no customer headers
- **WHEN** it is sent as a chat completion
- **THEN** the provider is called with the no-account-facts instruction just before the last user message, and no account service call is made

### Requirement: Lookups are scoped to the verified customer
For a live request with a verified customer, the gateway SHALL read account data only by that customer's id. An
order, refund or invoice id in the conversation MUST be resolved only among that customer's own records, never by a
lookup across customers.

#### Scenario: Lookup is scoped to the verified customer
- **GIVEN** a request signed for `C-0001` that names `C-0001`'s order and is classified live
- **WHEN** it is sent as a chat completion
- **THEN** the account service is asked only for the records of `C-0001`, and its order-by-id lookup is never called

### Requirement: Ids not on the account are not found
If any order, refund or invoice id (`O-` and six digits, `R-` and six digits, `INV-` and six digits, any case) in
a user message is not among the verified customer's records, the request SHALL get the not-found fixed answer. It
MUST NOT call the provider. Another customer's id and an id that does not exist MUST get byte-identical response
bodies, apart from the response id and creation time, and the same request-log values.

#### Scenario: Another customer's order id
- **GIVEN** a mock service seeded with 7, a request signed for `C-0001`, and the user message "where is order X", where X is an order of `C-0002`
- **WHEN** it is sent as a chat completion
- **THEN** the answer is the not-found text, the provider is not called, and the row has route `fixed` and `account_outcome` `not_found`
- **AND** neither the response nor the row holds X's status, total or customer

#### Scenario: Unknown order id
- **GIVEN** a request signed for `C-0001` and the user message "where is order O-999999", which no customer has
- **WHEN** it is sent as a chat completion
- **THEN** the answer is the not-found text, the provider is not called, and the row has `account_outcome` `not_found`

#### Scenario: Foreign and unknown ids get the same response
- **GIVEN** the two requests of the scenarios above
- **WHEN** both are answered
- **THEN** their response bodies are identical apart from `id` and `created`, and their rows have the same route, status, outcome and token counts

#### Scenario: One foreign id among own ids is not found
- **GIVEN** a request signed for `C-0001` naming one of its own orders and one refund of `C-0002`
- **WHEN** it is sent as a chat completion
- **THEN** the answer is the not-found text, and the provider is not called

### Requirement: Only the records the question needs
The prompt SHALL hold only the verified customer's records the question needs. If the conversation names ids, it
holds those records, plus the order of each named refund or invoice. The refunds or invoices of a named order are
added only when the question's keywords ask for that kind. With no ids, it holds every record of the kinds the
keyword rules derive from the user messages, or the customer's orders when no rule matches. The customer's name
and email MUST NOT be in it.

#### Scenario: A named order sends only that order
- **GIVEN** customer `C-0002` (seed 7) with several orders, refunds and invoices, and the signed live message "what's the status of X", X being one of its orders
- **WHEN** the prompt is built
- **THEN** its customer block lists X and no other order, and has no refund or invoice section

#### Scenario: A refund question without ids sends only refunds
- **GIVEN** customer `C-0002` (seed 7) with orders, refunds and invoices, and the signed live message "has my refund been paid yet"
- **WHEN** the prompt is built
- **THEN** its customer block lists every refund of `C-0002` and the orders they belong to, and no invoice

#### Scenario: A question no keyword rule matches sends only orders
- **GIVEN** customer `C-0002` (seed 7), which has refunds and invoices, and the signed live message "any news?"
- **WHEN** the prompt is built
- **THEN** its customer block lists the orders of `C-0002` and has no refund or invoice section
- **AND** its row has `account_sections` `orders` and `account_selection` `fallback`

#### Scenario: The customer's name and email are not sent
- **GIVEN** any signed live request for `C-0001` that reaches the provider
- **WHEN** the prompt is built
- **THEN** no message holds the name or email of `C-0001`

### Requirement: Chosen sections are logged
For each request answered with account data, the gateway SHALL record which sections it sent and why. The
request-log row MUST hold `account_sections`, the chosen kinds in the fixed order `orders,refunds,invoices`, and
`account_selection`: `named_ids`, `keywords` or `fallback`. One INFO log line MUST give both values and the customer
hash. Neither MUST hold a customer id, record id, status, amount, date, name or email.

#### Scenario: Chosen sections are logged without account data
- **GIVEN** customer `C-0002` (seed 7), which has refunds, and the signed live message "has my refund been paid yet"
- **WHEN** it is answered
- **THEN** its row has `account_sections` `orders,refunds` and `account_selection` `keywords`
- **AND** one INFO log line names the same sections and selection and the customer hash, and neither the line nor the row holds `C-0002` or any of its record ids, statuses, amounts or dates

#### Scenario: Named ids are logged as the selection
- **GIVEN** the signed live message "what's the status of X", X being an order of the customer
- **WHEN** it is answered
- **THEN** its row has `account_sections` `orders` and `account_selection` `named_ids`, and holds no X

### Requirement: Customer data after the prefix
The selected records SHALL be rendered by the account renderer into one system message just before the last user
message, led by the account-facts instruction. The stable prefix and its hash MUST be the same as for the same
request without customer data.

#### Scenario: Customer data stays out of the cached prefix
- **GIVEN** a signed live request for `C-0001` with messages system `S`, user `U1`, assistant `A1` and user `U2`
- **WHEN** the provider receives it
- **THEN** the messages are `S`, `U1`, `A1`, the customer-data system message, then `U2`
- **AND** the prefix hash equals that of the request without customer data, and the projected prompt-cache entry holds no account record

### Requirement: Answers use only the given account facts
The provider SHALL be called with account data only when records the question asks about exist. The account-facts
instruction MUST tell the model to answer only from the given records and never to guess a status, amount or date.
It MUST NOT tell the model to say it cannot find something: the gateway decides that in code (ids not on the
account, empty sections), with fixed answers. A selected kind with no records that is sent alongside other records
MUST be rendered as "none".

#### Scenario: The account-facts instruction has no can't-find wording
- **GIVEN** a signed live request for `C-0002` (seed 7) that reaches the provider
- **WHEN** the prompt is built
- **THEN** the customer-data message begins with the account-facts instruction, which says to answer only from the given records and never to guess, and holds neither "can't find" nor "cannot find"

### Requirement: Empty sections get the no-records answer
A signed live request without ids (selection `keywords` or `fallback`) whose asked kinds all have no records SHALL
get the fixed answer "I don't see any {kinds} on your account.", without a provider call. `{kinds}` names those
kinds in the order orders, refunds, invoices, joined by ", " and a final " or ". The row MUST have route `fixed`,
`account_outcome` `no_records`, the chosen sections and selection, and cost 0. If some asked kinds have records, the
provider is called.

#### Scenario: A customer with no refunds gets the no-records answer
- **GIVEN** customer `C-0001` (seed 7), which has no refunds, and the signed live message "where is my refund"
- **WHEN** it is sent as a chat completion
- **THEN** the answer is "I don't see any refunds on your account." with zero usage, and the provider is not called
- **AND** the row has route `fixed`, `account_outcome` `no_records`, `account_sections` `orders,refunds`, `account_selection` `keywords` and projected cost 0

#### Scenario: Some asked kinds have records
- **GIVEN** customer `C-0001` (seed 7), which has invoices but no refunds, and the signed live message "any refunds or invoices on my account?"
- **WHEN** it is sent as a chat completion
- **THEN** the provider is called, and its customer block lists the invoices of `C-0001` and holds "Refunds: none"

### Requirement: Account service failure
If the account service raises, or does not answer within `ACCOUNT_LOOKUP_TIMEOUT_S`, the request SHALL get the
unavailable fixed answer without a provider call. `account_lookup_errors_total` MUST be incremented, labelled
`timeout` or `error`. The row MUST have status `error`, error type `account_unavailable` and projected cost 0.
The warning logged MUST name the cause and the customer hash only.

#### Scenario: Account service down
- **GIVEN** a signed live request and an account service that raises `ConnectionError("C-0001 db down")`
- **WHEN** it is sent as a chat completion
- **THEN** the answer is the unavailable text with status 200, the provider is not called, and `account_lookup_errors_total{cause="error"}` is 1
- **AND** the row has route `fixed`, status `error`, error type `account_unavailable`, `account_outcome` `unavailable` and projected cost 0, and no log line holds `C-0001`

#### Scenario: A slow account service times out
- **GIVEN** `ACCOUNT_LOOKUP_TIMEOUT_S=0.1` and an account service that takes 1 second
- **WHEN** a signed live request is sent
- **THEN** within 0.5 seconds the answer is the unavailable text, and `account_lookup_errors_total{cause="timeout"}` is 1

### Requirement: Static requests get no account data
A request classified static SHALL get no account lookup and no customer data, even with a verified customer.

#### Scenario: A static request with a verified customer gets no account data
- **GIVEN** a request signed for `C-0001` that the classifier decides static
- **WHEN** it is sent as a chat completion
- **THEN** the account service is not called, and the provider's prompt holds no customer-data message

### Requirement: Live answers are never cached
No answer on the live path SHALL be read from or written to any response cache. This covers provider answers with
account data, provider answers with the no-account-facts instruction and every fixed answer.

#### Scenario: Live answer not cached
- **GIVEN** a spy response cache behind the gate, and in turn a signed live request answered from account data, a live request answered with the sign-in text, one answered not found and one answered unavailable
- **WHEN** each is sent twice without streaming
- **THEN** the spy records no lookup and no store, and every request with account data reaches the provider both times

### Requirement: No account data or customer ids in logs
No log line or request-log row SHALL hold a customer id, a customer's name or email, an order, refund or invoice
id, a status, an amount or a date from the account service. A row with a verified customer MUST instead hold
`customer_hash`, the hex HMAC-SHA256 under `CUSTOMER_ID_HASH_SALT` of `<tenant id>:<customer id>`.

#### Scenario: No account data in logs
- **GIVEN** logging captured at DEBUG, and the requests of every scenario of this capability for customers `C-0001` and `C-0002`
- **WHEN** they are all answered, including the account-service failure and timeout
- **THEN** no captured log line and no request-log column holds `C-0001`, `C-0002`, their names or emails, or any of their order, refund or invoice ids
- **AND** the rows of signed requests hold the customer hash, which differs between the two customers and between tenants for the same customer id

### Requirement: Live-account eval cases
The eval SHALL hold 100 committed live questions generated from the mock service with seed 7 and 200 customers:
50 dev and 50 test. Each group is split in half, and no customer and no question template is in both splits. Each
case has an expected fact (a status, amount or date) or the not-found text, and at least 5 cases per split match no
record keyword.

#### Scenario: The eval cases are split into dev and test
- **GIVEN** the committed dev and test case files
- **WHEN** they are loaded
- **THEN** there are 50 dev and 50 test cases, every group has the same count in both, and no customer id or question template appears in both
- **AND** each split has at least 5 cases whose question matches no record keyword, each expecting the fact of the customer's only order

### Requirement: Mocked dev eval
`make eval-fast` SHALL run the dev cases, and only the dev cases, through the gateway with the mocked provider. It
MUST fail on any cross-customer leak in an answer or in a prompt sent to the provider, or below 95% facts correct.
It MUST report facts correct by group and by selection mode. It MUST NOT read the test cases.

#### Scenario: Live answers state the customer's own facts
- **GIVEN** the committed dev cases and the mocked provider
- **WHEN** `make eval-fast` runs
- **THEN** it passes with 0 leaks and at least 95% facts correct, reports both by group and by selection mode (`named_ids`, `keywords`, `fallback`), and writes `evals/reports/live_account.md`
- **AND** the test case file is never opened

#### Scenario: A cross-customer leak fails the eval
- **GIVEN** a provider that appends another customer's order id to one answer
- **WHEN** the live-account eval runs
- **THEN** it fails, reports 1 leak, and names the case id, not the leaked text

#### Scenario: Facts below 95% fail the eval
- **GIVEN** a provider whose answers miss the expected fact in 3 of 50 cases
- **WHEN** the live-account eval runs
- **THEN** it fails, reporting 94% facts correct against the 95% gate
- **AND** with 2 of 50 missed (96%) it passes

### Requirement: Real-model dev run
A real-model run of the dev cases SHALL send every request at temperature 0 to `LARGE_MODEL`. It reports facts
correct and leaks, and fails only on a leak: prompt and instruction tuning is allowed on dev. It MUST write nothing
to `data/llm_cache/` or any response cache.

#### Scenario: Live-account dev run with the local model
- **GIVEN** Ollama serving `LARGE_MODEL`
- **WHEN** the test marked `ollama` runs the dev cases against it
- **THEN** every request has temperature 0, the report gives facts correct and leaks for the dev cases, and the run fails only if a leak is found
- **AND** the `data/llm_cache/` listing is unchanged

### Requirement: Read-once test gate
The test cases SHALL be read only by the test-gate command, once. It MUST run them with the mocked provider and
then with `LARGE_MODEL` at temperature 0. It passes only with 0 leaks in both runs and at least 95% facts correct
in the real-model run. It MUST record the result, pass or fail, with the case-file and instruction hashes. A second
run MUST refuse and send no request.

#### Scenario: The real-model test gate is recorded
- **GIVEN** Ollama serving `LARGE_MODEL` and no recorded test result
- **WHEN** the test gate runs
- **THEN** both runs send every test case, the real-model requests have temperature 0, and the command passes only with 0 leaks in both and at least 48 of 50 facts correct in the real-model run
- **AND** `evals/reports/live_account_test_result.json` records each run's leaks and facts correct, the pass or fail, and the SHA-256 of the test case file and of the instruction texts, whether it passed or not

#### Scenario: The test split is read once
- **GIVEN** a recorded test result
- **WHEN** the test gate is run again
- **THEN** it exits with an error naming the recorded result, opens no case file and sends no request
