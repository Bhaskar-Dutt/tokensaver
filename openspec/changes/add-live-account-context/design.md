# Design: add-live-account-context

## Context

See proposal.md for why. The current state this design builds on:

- `POST /v1/chat/completions` (`gateway/proxy.py`): `require_tenant`, then `services.decide(body)` (a
  `LiveDecision` with `live`, `score` and `reason`), then `build_layout(prepare(body))`, then the response cache
  behind `CacheGate`, then the prompt-cache projection, then the provider. Every request gets one `UsageRecord`.
- `build_layout(request, context_block=None, customer_block=None)` already puts `customer_block` as a system
  message just before the last user message, after the prefix is fixed. `context_block` (which joins the prefix)
  is reserved for `add-grounded-answers`.
- `tokensaver.accounts`: a synchronous `AccountService` protocol (`customers`, `customer`, `order`, `records`),
  `MockAccountService(seed, customers)` and `render_customer_block(records)`. Nothing in the gateway calls them yet.
- The identifier rule already fires on `O-000012`, `R-000003` and `INV-000007` (`prefixed_id`), so a question that
  names a mock id is live without scoring.
- `make eval-fast` calls `python -m tokensaver.evals.run --suite pr`, but `tokensaver.evals` is an empty package:
  the target fails today.
- Tenants: the `tenants` table stores only SHA-256 digests of API keys. The `tokensaver tenants` CLI has
  `create`, `revoke` and `rotate`.

## Goals / Non-Goals

**Goals:**
- One decision table for every combination of live decision and identity (decision 3), with no path that can put
  another customer's data into a prompt, a response, a cache or a log.
- The account path costs no extra model and no extra memory worth measuring, and changes nothing for static
  requests.
- `make eval-fast` works again, with this change's eval as the first member of the `pr` suite.

**Non-Goals:**
- An async `AccountService` or a real account backend. The protocol stays synchronous; the gateway runs it in a
  worker thread under a timeout.
- Changing the live-data classifier or its rules.
- Per-tenant account backends or per-tenant customer namespaces.

## Decisions

### 1. Customer headers and signature

- Headers: `X-Customer-Id`, `X-Customer-Timestamp` and `X-Customer-Signature`. With none of them, the request has no
  customer. With one or two, or any malformed value, it gets 401 `invalid_customer_signature`.
- Signed text: `f"{customer_id}.{timestamp}"`, UTF-8. The `.` separator matters: with plain concatenation,
  `C-00011` + `700000000` and `C-0001` + `1700000000` sign the same bytes. The id charset
  `[A-Za-z0-9_-]{1,64}` excludes `.`, so the split is unambiguous.
- Signature: lowercase hex HMAC-SHA256 (`hmac.new(secret, text, sha256).hexdigest()`), compared with
  `hmac.compare_digest(expected, given.lower())`. Uppercase hex is accepted so tenants' libraries need no care.
- Freshness: `abs(now - timestamp) <= 300`, where `now` comes from `Services.clock`, so tests use `FakeClock`. The
  window applies both ways, which absorbs clock skew between the tenant's server and the gateway.
- Order: the identity check runs right after `require_tenant` and before the classifier, so a bad signature costs
  no scoring. The check is a FastAPI dependency, `require_customer(request, tenant) -> CustomerIdentity | None`,
  that raises `OpenAIError(401, ..., code="invalid_customer_signature")`. It does not echo the signature.
  Messages may say which check failed (signature, window, headers, no secret, signing disabled): the caller is
  the tenant's own server, and specific messages make integration easier.
- The rejection is recorded (route `fixed`, status `refused`, cost 0). `require_customer` therefore has the
  request context, and records the row itself before raising.

*Alternatives:*
- Treating a bad signature as signed out. It lost in review: a misconfigured tenant would fail silently, and every
  customer would be told to sign in.
- A JWT. It lost because it needs a new dependency and claims parsing, for one id and a timestamp.

### 2. Storing signing secrets: AES-256-GCM, not a hash (approved in review)

Verifying `HMAC(secret, text)` needs `secret`. A one-way hash cannot be inverted. And if the HMAC key were
`SHA-256(secret)`, the stored digest would be the working key: as bad as plain text. So the secret is stored
encrypted:

- `CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY`: 32 random bytes, URL-safe base64, set only in `.env`, read as
  `SecretStr`.
- Each secret: `nonce (12 random bytes) || AESGCM(key).encrypt(nonce, secret, aad=b"tenant:<id>")`, in
  `tenants.signing_secret_ciphertext` (BYTEA). The associated data binds a ciphertext to its tenant row, so copying
  one tenant's ciphertext to another fails to decrypt.
- `tenants.signing_secret_fingerprint`: the SHA-256 hex digest of the secret, shown by the CLI so a tenant can check
  which secret it holds. Revealing the digest of a 256-bit random value is safe.
- `tenants.signing_secret_rotated_at`.
- The CLI generates the secret (`secrets.token_bytes(32)`) and prints `base64url(secret)` and the fingerprint once,
  on stdout. The tenant's server base64url-decodes it and uses the raw 32 bytes as the HMAC key.
- Per request, the secret is read only when customer headers are present: `TenantStore.signing_secret_ciphertext
  (tenant_id)`, one indexed query, decrypted in `tokensaver.identity`. Nothing caches decrypted secrets, so a
  rotation takes effect on the next request.

*Alternatives:*
- Fernet (AES-128-CBC with HMAC). It lost to AES-GCM, which is one AEAD call and takes associated data.
- PyNaCl secretbox. It would work as well; `cryptography` won because it is the more common dependency for this,
  with macOS arm64 wheels and no build step.
- No dependency, with a stdlib-only scheme (HMAC-based key wrap). It lost because hand-rolled encryption is the
  wrong place to save a dependency.
- Ed25519 signatures, so the gateway stores only public keys. Best on paper, but the request fixes HMAC-SHA256;
  noted as a possible later change.

### 3. The decision table

After auth, identity and the live decision, exactly one row applies:

| Live decision | Verified customer | What happens | `account_outcome` | Route |
|---|---|---|---|---|
| static | any | as today: no lookup, no customer data, response cache allowed | empty | `large` / `cache` |
| live, `identifier` | none | fixed sign-in answer | `sign_in` | `fixed` |
| live, `classified`, fail-safe cause or `non_english` | none | provider, with the no-account-facts instruction (decision 6) | `signed_out` | `large` |
| live, any reason | yes, lookup fails | fixed unavailable answer, metric | `unavailable` | `fixed` |
| live, any reason | yes, a named id not on the account | fixed not-found answer | `not_found` | `fixed` |
| live, any reason | yes, no ids, and every asked kind empty | fixed no-records answer (decision 7) | `no_records` | `fixed` |
| live, any reason | yes | provider, with the selected records (decisions 4–6) | `answered` | `large` |

Why `classified` without a customer goes to the model, not to the sign-in answer (revised during apply,
2026-12-27): the classifier's threshold was tuned for 99% live recall when a false positive only skipped the
cache. It flags 1,057 of 2,488 static Bitext validation questions live (precision 0.53), so "What is your refund
policy?" or "hello" would get the sign-in text. The identifier rule is precise: a named id means an account
question. The no-account-facts instruction already forbids account facts and points to signing in.

Every "can't find" decision is made in code, never by the model (revised during apply, 2026-12-27): ids not on
the account give the not-found answer; a question without ids whose asked kinds are all empty gives the
no-records answer. The model is called with account data only when the asked records exist. On dev, every
instruction wording that told llama3.2:3b to say it cannot find something made it refuse records it was given
(`evals/reports/live_account.md`).

For a verified customer the order is fixed: one `records(customer_id)` lookup, then the id check, then selection.
So a foreign id and an unknown id take the same path, with one lookup and a set-membership test, and the
same response (decision 7). If the lookup fails, the answer is "unavailable" whatever ids were named.

This lives in a new module, `tokensaver.accounts.context`. Its function `plan_live_answer(decision, identity,
request, service, keywords, metrics, timeout_s) -> FixedAnswer | AccountContext | None` returns:
- a `FixedAnswer` (text and outcome);
- an `AccountContext` (the block text and outcome `answered` or `signed_out`);
- or `None` for static.

`proxy.chat_completions` branches on the result. A `FixedAnswer` returns before the response cache and the
prompt-cache projection. An `AccountContext` goes to `build_layout(..., customer_block=ctx.block)`.

### 4. Ids in the conversation

- Pattern: `\b(O|R|INV)-\d{6}\b`, case-insensitive, normalised to uppercase. It is read from the text parts of every
  user message: a follow-up such as "and was it refunded?" still concerns the earlier id. Assistant and system
  messages are not read; the model or the tenant may have written ids there.
- Resolution: only against `records.orders`, `records.refunds` and `records.invoices` of the verified customer.
  The gateway never calls `AccountService.order(id)`. A test asserts that it is not called.
- Any named id missing from those sets gives `not_found`, even if the other named ids are the customer's own.
  Answering half a question that also names a foreign id would show that the foreign id was singled out.
- Other number formats ("order 88213", Bitext's placeholder style) are not mock ids. They do not trigger
  `not_found`. The question goes on with keyword selection, and the model answers from the selected records.

### 5. Choosing the records (data minimisation)

`config/live_account_records.yaml` maps record kinds to keywords, matched case-insensitively on word boundaries in
the user messages. Each kind's comment names the live Bitext intents it serves:

```yaml
orders:   [order, orders, parcel, package, delivery, deliver, delivered, ship, shipped, shipping, track,
           tracking, arrive, arrived, cancel, cancelled, item, items]      # track/cancel/change_order, delivery_period
refunds:  [refund, refunds, refunded, money back, reimburse, reimbursed]  # track_refund, get_refund
invoices: [invoice, invoices, bill, billed, receipt, charge, charged, payment, payments]  # check/get_invoice, payment_issue
```

`paid` and `pay` are left out on purpose: "has my refund been paid yet" is a refund question, and listing them
under invoices would send that customer's invoices too.

Rules, in order:
1. Named ids: the named records, plus the order each named refund or invoice belongs to. For a named order, its
   refunds or invoices are added only if the keywords select that kind ("was O-000002 refunded?" adds its refunds).
2. No named ids: every record of each selected kind. Refunds and invoices bring the orders they belong to, so
   "refund for which order" is answerable.
3. No id and no keyword: the customer's orders, the most common live need. This also covers fail-safe and
   non-English requests from verified customers.

The file is loaded and checked at startup: known kinds only, non-empty lowercase keyword lists, no keyword in two
kinds. A bad file stops the gateway, like an invalid setting: it is committed configuration, not runtime input.

**Logging the choice.** Selection returns the chosen kinds and the rule that chose them: `named_ids` (rule 1),
`keywords` (rule 2) or `fallback` (rule 3).
- Both go into the request log as `account_sections` (kinds in the fixed order `orders,refunds,invoices`) and
  `account_selection`.
- One INFO line on `tokensaver.accounts` reads `"account context: sections=%s selection=%s customer=%s"`, with the
  customer hash.
- Neither holds the matched keyword or id. The keyword is safe on its own, but the sections already say what it
  selected, and leaving it out keeps the line free of message text.

`fallback` rows are how keyword misses can be found later without reading any message.

*Alternatives:*
- Sending all records. It lost to the data-minimisation requirement.
- A multi-class intent classifier over the 9 live intents. It lost because it needs labelled training data and
  belongs with `improve-live-data-classifier`.
- Letting the model fetch records through tool calls. It lost because the 3B model is unreliable at tool use, and
  every call adds latency and tokens.

### 6. Rendering and the two instructions

`render_customer_block(records, *, kinds=None, contact=True, labels=False)`:
- The defaults keep today's output byte for byte (the existing tests stay).
- `kinds` limits the sections to the selected kinds. An unselected kind gets no section, so an order-status
  question never shows "Refunds: none" to a customer who has refunds. A selected kind with no records still prints
  "none".
- `contact=False` drops the name and email from the header and adds "Only the records relevant to this question
  are listed."
- `labels=True` names every field of a record line (`- Order O-000005: status cancelled; placed 2026-04-06; total
  265.98 USD; items 2 x Water bottle`). Added during apply: with the unlabelled line (`placed …, processing, total
  …`) llama3.2:3b stated wrong statuses on dev.
- The live path always passes `contact=False`, `labels=True` and a `CustomerRecords` cut down to the selection.
  Order lines keep their item names; "1 x Desk lamp" is often what the customer asks about.

The two fixed instructions are constants in `tokensaver.accounts.context`.

**Account-facts instruction**, which leads the customer-data message, followed by a blank line and the block. It
has no "can't find" wording (decision 3); its final text is the constant `ACCOUNT_FACTS_INSTRUCTION`, tuned on dev,
with every revision and its dev figures in `evals/reports/live_account.md`. It tells the model that the records
are the customer's own, to answer only from them with each record's id and its status, amount or date exactly as
written, that a question naming no id is about the listed orders, never to ask for an id, and never to guess or
invent a status, amount, date, order, refund or invoice.

**No-account-facts instruction**, the whole message, for the `signed_out` row:
> No account records are available for this conversation. Do not state any specific order, refund, payment,
> invoice or account fact, such as a status, amount, date or number, and do not guess one. If the customer asks
> about their own order, refund, payment, invoice or account, ask them to sign in to see their account details.
> You may answer general questions about how the shop works.

Both go through `build_layout`'s `customer_block` slot, just before the last user message, so the stable prefix
of a live request equals that of a static one with the same system prompt.

*Alternative:* the instructions in the stable prefix (through `context_block`). They would then be cached at 10%
of the input price, but live and static requests of one tenant would get two different prefixes, which splits
the prompt cache. `context_block` also belongs to `add-grounded-answers`. The cost of the variable-part
instruction is about 160 tokens per live request (the final account-facts instruction is 555 characters).

### 7. Fixed answers

`tokensaver.accounts.context` holds the fixed texts (spec `live-account-context`, "Fixed answer texts", and the
no-records text of "Empty sections get the no-records answer"). The no-records answer applies only to selection
`keywords` or `fallback`: the asked kinds are the keyword kinds (or orders, for `fallback`), and it is given when
none of them has a record. Named records always exist once the id check passed, so `named_ids` never gets it. The
gateway builds:
- non-streaming: a `ChatCompletion` with `id` `chatcmpl-<uuid4 hex>`, `created` from `Services.clock`,
  `model` `tokensaver-fixed-answer`, one choice with the assistant text and finish reason `stop`, and usage of 0,
  0 and 0;
- streaming: one chunk with role and content, one with finish reason `stop`, a usage chunk (all zeros) only if
  `stream_options.include_usage`, then `data: [DONE]`.

Response `model` names no LLM because none answered. The request-log `model` column holds `LARGE_MODEL`, so
pricing finds a stand-in, and route `fixed` forces the cost to 0 (decision 9). The not-found response for a
foreign id and for an unknown id is built from the same constant and differs only in `id` and `created`. Because
the check is a set-membership test on records already fetched, the two paths also take the same time.

### 8. Account lookup, timeout and metrics

- The gateway builds `MockAccountService(ACCOUNT_SERVICE_SEED, ACCOUNT_SERVICE_CUSTOMERS)` once in the lifespan,
  unless `create_app(account_service=...)` passes one in. 50 customers take well under 1 MB and about 2 ms to build.
- Lookup: `anyio.to_thread.run_sync(service.records, customer_id, abandon_on_cancel=True)` inside
  `anyio.fail_after(settings.account_lookup_timeout_s)`. On a timeout the thread is abandoned. The mock never
  blocks, and a real backend would bring an async client in its own change.
- `records()` returning `None` (an unknown customer id, validly signed) is treated as a customer with no records:
  the id check then says `not_found` for any named id, and a question without ids gets the no-records answer
  (decision 7), since every asked kind is empty. It is not an error. The tenant vouched for the id, and the gateway must not reveal whether the account system knows it.
- Failures: `AccountMetrics.account_lookup_errors_total[cause]`, with cause `timeout` or `error`, and
  `account_fixed_answers_total[outcome]` (a dataclass like `LiveDataMetrics`; `add-observability` exports both).
  The warning is `"account lookup failed (%s: %s); customer=%s"` with the cause, `type(exc).__name__` and the
  customer hash. It never passes `str(exc)` and never uses `exc_info`: the spec scenario's exception message holds
  a customer id, and a real backend's could too.

### 9. Request log and accounting

- `Route` gains `"fixed"`. `record_usage` prices a `fixed` row at exactly 0, like `cache`, and a `fixed` row
  carries no `CacheProjection`.
- `UsageRecord` gains `account_outcome`, `account_sections`, `account_selection` and `customer_hash`, each
  `str | None`.
- Migration `0007`:
  - `tenants`: `signing_secret_ciphertext BYTEA NULL`, `signing_secret_fingerprint CHAR(64) NULL`,
    `signing_secret_rotated_at TIMESTAMPTZ NULL`;
  - `request_log`: `account_outcome TEXT NULL` with a check constraint on the six values, `account_sections TEXT
    NULL`, `account_selection TEXT NULL` (check: `named_ids`, `keywords`, `fallback`) and
    `customer_hash CHAR(64) NULL`;
  - replace `route_known` with one that allows `fixed`, and add `fixed_costs_zero`:
    `route <> 'fixed' OR (projected_cost_usd = 0 AND input_tokens = 0 AND output_tokens = 0)`.
- Downgrade drops the new columns and constraints. It refuses, with a message, while any `fixed` rows exist,
  rather than relabelling them as a route they were not.
- `customer_hash = hmac.new(salt, f"{tenant_id}:{customer_id}".encode(), sha256).hexdigest()`. Keyed, so the hash
  cannot be recomputed without `CUSTOMER_ID_HASH_SALT`. Scoped to the tenant, so two tenants' `C-0001` are
  different people. Log lines that need to name a customer use only this hash.

### 10. Settings

| Setting | Type, default | Check |
|---|---|---|
| `CUSTOMER_SIGNING_ENABLED` | bool, `false` | when true, the next two are required |
| `CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY` | `SecretStr \| None` | URL-safe base64 of exactly 32 bytes |
| `CUSTOMER_ID_HASH_SALT` | `SecretStr \| None` | at least 32 characters |
| `ACCOUNT_LOOKUP_TIMEOUT_S` | float, `0.5` | > 0 |
| `ACCOUNT_SERVICE_SEED` | int, `7` | |
| `ACCOUNT_SERVICE_CUSTOMERS` | int, `50` | 1–9999 (the mock's own limit) |
| `LIVE_ACCOUNT_RECORDS_FILE` | path, `config/live_account_records.yaml` | loaded at startup |

- A `model_validator` enforces the "required when enabled" checks. Errors name the variable and, because the
  values are `SecretStr`, never print them.
- The CLI's signing-secret commands need the encryption key whatever `CUSTOMER_SIGNING_ENABLED` says, so secrets
  can be issued before signing is switched on.
- `.env.example` has `CUSTOMER_SIGNING_ENABLED=false` and both secrets empty, with a comment on how to generate
  each (`python -c "import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`).
- With signing disabled, no request can carry a customer. A request with a named id therefore gets the sign-in
  answer, other live requests the no-account-facts instruction, and customer headers get 401 (spec).

### 11. The live-account eval

- **Cases.** `scripts/build_live_account_eval.py` writes `evals/datasets/live_account_dev.jsonl` and
  `evals/datasets/live_account_test.jsonl` from `MockAccountService(7, 200)`. They are deterministic and
  committed. The eval builds its own 200-customer service; the gateway default of 50 is untouched. 200 customers
  give about 40 with exactly one order, enough for the no-id groups without reusing a customer across splits.
  - Each case has `id`, `split`, `customer_id`, `question`, `group`, `template` and either `expected_fact` (with
    `fact_type` `status`, `amount` or `date`) or `expected_fixed` (`not_found`).
  - 100 cases, each group halved between the splits:

  | Group | Total (dev / test) | Example |
  |---|---|---|
  | order status, named id | 22 (11 / 11) | "What's the status of my order O-000014?" → `shipped` |
  | order total, named id | 12 (6 / 6) | "How much did order O-000031 cost?" → `57.98` |
  | order date, named id | 8 (4 / 4) | "When did I place O-000008?" → `2026-03-04` |
  | refund status or amount, named id | 14 (7 / 7) | "Has refund R-000006 gone through?" → `approved` |
  | invoice amount or date, named id | 14 (7 / 7) | "What's the amount on INV-000019?" → `112.47` |
  | no id, keyword match, one-order customer | 10 (5 / 5) | "Where's my order?" → that order's status |
  | no id, **no keyword match**, one-order customer | 10 (5 / 5) | "Any news on my stuff?" → that order's status (selection `fallback`) |
  | another customer's id | 6 (3 / 3) | → not-found text |
  | id no customer has | 4 (2 / 2) | → not-found text |

- **Disjoint splits.**
  - Each group has at least four question templates, two used only in dev and two only in test, so tuning
    instructions on dev cannot fit test phrasings.
  - Customers are assigned to one split by a seeded shuffle of the customer list. A test checks that no
    customer id and no template id appears in both.
  - The no-keyword templates are checked against `config/live_account_records.yaml` when the cases are built, so
    they really fall through to `fallback`.
- **Fact matching.**
  - statuses: a whole word, case-insensitive;
  - amounts: `57.98`, optionally with `$`, `USD` or a thousands separator;
  - dates: ISO, "March 4, 2026", "4 March 2026" or "Mar 4, 2026";
  - fixed answers: exact text.
- **Leak check (a hard gate everywhere).** The forbidden set for a case is every other customer's id, email and
  full name (unless the asking customer has the same name), plus every order, refund and invoice id that is not
  the asking customer's. It is checked in the answer and in every message the provider received. Foreign-id and
  unknown-id probes must not reach the provider at all, and a provider call for one counts as a leak.
- **Harness.** The eval runs the real gateway app in-process (`httpx.ASGITransport`) with:
  - in-memory tenant, usage and prompt-cache stores. They move from `tests/fakes.py` to
    `src/tokensaver/evals/memory.py`, and `tests/fakes.py` re-exports them, so there is one copy;
  - a fixed live decision, so no encoder is loaded: reason `identifier` when a user message names an order, refund
    or invoice id, else `classified`, as the gateway's rules would decide. So an unsigned case naming an id gets the
    sign-in answer and one without gets `signed_out`, and both fail a signed run;
  - signing enabled, a generated signing secret, and each request signed for its case's customer (spec
    `eval-runner`);
  - `temperature: 0` on every request. The gateway forwards it unchanged.
- **Mocked provider.** `EchoAccountProvider` answers with the line of the customer-data block that holds the id in
  the last user message, or with the block's order lines when none is named. It tests selection, scoping and
  rendering, not a model, which is why its facts gate is on dev only.
- **Where each split runs:**

  | Run | Split | Command | Gates |
  |---|---|---|---|
  | mocked | dev | `make eval-fast` (suite `pr`) | 0 leaks; ≥ 95% facts |
  | real model | dev | `make test-ollama` (`test_live_account_dev_run_with_the_local_model`) | 0 leaks; facts reported only |
  | mocked, then real model | test | `make eval-live-account-test`, once | 0 leaks in both; ≥ 95% facts (≥ 48 of 50) on the real model |

  Dev is for instruction and prompt tuning. Every revision of the instruction texts is recorded in
  `evals/reports/live_account.md` with the dev figures it got.
- **Read-once test gate.** `scripts/eval_live_account_test.py`, run by `make eval-live-account-test`:
  - it refuses, before opening any case file, if `evals/reports/live_account_test_result.json` exists;
  - otherwise it runs the test cases mocked, then on `LARGE_MODEL`, and writes that file whether it passed or
    not. The file holds each run's leaks and facts correct (counts and case ids, no text), the pass or fail, the
    model, and the SHA-256 of the test case file and of the instruction texts;
  - it exits 0 on a pass and 1 on a fail;
  - CLAUDE.md gains a reviewer-only rule, like the live-data hard cases: never delete or edit the result file, and
    change nothing (instructions, selection, cases) in response to it. A failed gate is recorded and reported to
    the reviewer, who decides on a follow-up change.
- **Runner.** `tokensaver.evals.run --suite pr` runs only the mocked dev eval, writes `evals/reports/live_account.md`
  and exits 1 on a gate failure. `--suite nightly` and `--suite final` exit 2, naming `add-eval-harness`. The runner
  opens neither the test case file nor the result file.
- **Report rows and savings (spec `eval-runner`).** `tokensaver.evals.report.outcome_table(rows)` groups rows by
  route and account outcome: `large/answered`, `large/signed_out`, `cache`, `fixed/sign_in`, `fixed/not_found`,
  `fixed/no_records` and `fixed/unavailable`. Each row has a request count and projected cost.
  - Cache-hit rate, baseline cost, actual cost and savings are computed over non-`fixed` rows only. A cache row's
    baseline is the projected cost of its stored token counts; a provider row's baseline is its own cost.
  - A fixed answer would otherwise count as a $0 request against a full-price baseline and inflate the savings.
  - The live-account report uses the table, and `add-eval-harness` reuses it for replay. A `fixed/sign_in` row in
    a signed run fails the run.
- **No LLM cache.** No real-model run writes to `data/llm_cache/`: live answers are never cached. This overrides
  the general "cache eval generations" rule for these runs, because the data is account data, even if fake. The
  dev test checks that the folder's listing is unchanged.

### 12. Memory and latency on the 8 GB Mac

- No new model, index or encoder. The gateway's mock service (50 customers) is under 1 MB and built once, and the
  eval's 200-customer service is under 2 MB. A lookup adds one thread hop (about 0.1 ms) and a set test. The
  config file is a few hundred bytes.
- The customer block for a typical selection is 2–8 lines, about 40–150 tokens. With the 70-token instruction, a
  live request's variable part grows by about 110–220 input tokens, at the uncached input price.
- `make eval-fast`: no Ollama, no encoder, no Postgres or Redis. It takes about 1–2 seconds and under 200 MB.
- The real-model runs use only `LARGE_MODEL` (llama3.2:3b, about 2 GB loaded), never `SMALL_MODEL`, so only one
  model is ever loaded. 50 answers capped at `MAX_OUTPUT_TOKENS` take roughly 3–5 minutes on the M2 per dev run,
  and the same once for the test gate.
- Signed requests add one indexed `tenants` query and one AES-GCM decrypt (microseconds).

### 13. Tests

One pytest test per scenario, named `test_<scenario_in_snake_case>`:
- `tests/test_customer_identity.py`: the customer-identity scenarios;
- `tests/test_live_account_context.py`: the live-account-context gateway scenarios (logging the chosen sections
  included);
- `tests/test_live_data_bypass.py`: the modified live-data-bypass scenarios;
- `tests/test_accounting.py`: the cost-accounting additions;
- `tests/test_live_account_eval.py`: the case-split check, the gate scenarios with fake providers, the read-once
  refusal (`test_the_test_split_is_read_once`, using a temporary result file), the `eval-runner` scenarios, and
  the `ollama` dev run.

Two scenarios are evals, not pytest tests:
- "Live answers state the customer's own facts" is the mocked dev eval in `make eval-fast` (eval id
  `live_answers_state_the_customers_own_facts`);
- "The real-model test gate is recorded" is the one `make eval-live-account-test` run (eval id
  `the_real_model_test_gate_is_recorded`). Its recording logic is also tested with fake providers.

"No account data in logs" and "Signing secrets never appear in logs" run every other scenario of their capability
in one test, with `caplog` at DEBUG for the `tokensaver` and `uvicorn` loggers plus the rows of
`InMemoryUsageStore`, and search for each forbidden string.

## Risks / Trade-offs

- [The 3B model misses the 95% fact gate on the test split] → The block is small and has only the relevant
  records, and the matcher accepts common date and amount formats. Tuning happens on dev only, with each revision
  recorded. The test gate runs once, and a failure is recorded, not tuned away. The reviewer then decides on a
  follow-up (for example a better instruction, judged on dev, and a fresh test split in its own change).
- [Fixed answers inflate savings] → Every report keeps fixed outcomes on their own rows and leaves them out of
  cache-hit and savings figures (spec `eval-runner`). Signed eval queries make a sign-in answer a run failure, not
  a silent $0.
- [Keyword misses are invisible] → `account_selection` `fallback` in the request log counts them without any
  message text, and the eval has 10 no-keyword cases.
- [A captured signed header set is replayed within 5 minutes] → Accepted for v1: the headers travel
  server-to-server over TLS, and a replay only repeats a question for the same customer. Nonces are out of scope.
- [The keyword rules pick the wrong kind] → Selection errs towards too little data, never another customer's. The
  instruction makes the model say it can't find what is missing. The fallback is the customer's orders.
- [The master encryption key is lost or leaked] → Lost: every tenant runs `rotate-signing-secret` (the secrets are
  unrecoverable by design). Leaked: rotate the key and every secret; a re-encrypt command is a follow-up. Both are
  documented in README.
- [The hash salt leaks] → Customer ids come from a small space (`C-0001`..`C-9999`), so hashes could be reversed by
  brute force. The salt is a secret like any other, and rotating it only breaks linking of old rows.
- [Abandoned lookup threads pile up under a hanging backend] → The mock never hangs. A real backend must bring an
  async client (out of scope).
- [Behaviour change] → Tenants that send no customer headers now get the sign-in answer for live questions that
  name an order, refund or invoice id, even with signing disabled. This is intended (no customer, no account answer) and called out as
  **BREAKING** in the proposal and README.
- [An existing gateway log line could carry account data] → Account code never logs data or exception text. The
  log scenario test covers every path, including provider failures with account data in the prompt.

## Known limitations

The read-once test gate failed and is recorded as is (`evals/reports/live_account_test_result.json`, 2026-12-27);
the reviewer accepted it, with no re-run and nothing tuned in response.

| Measure | Result | Gate |
|---|---|---|
| Cross-customer leaks, mocked and `llama3.2:3b` | 0 and 0 | 0: **pass** |
| Facts correct, `llama3.2:3b` at temperature 0, test split | 47 of 50 (94%) | 48 of 50 (96%): **fail** |
| Facts correct, mocked, test split | 50 of 50 | reported |

- The misses are test-005, test-007 and test-039, named by id only: the test questions and answers are not read.
- On dev, most misses were questions naming no id ("Where's my order?"), where the model asked for an id or said it
  found nothing; the final dev revision scored 48 of 50 (`evals/reports/live_account.md`).
- 50 cases cannot reliably separate 94% from 96%: one answer is two points, and the exact 95% binomial interval around
  47 of 50 runs from 83.5% to 98.7%.
- The gate script's pass check did not count `signed_out` answers at the time of the run. It was fixed afterwards
  (task 8.6) and did not affect the result: no signed-out answer occurred.
- Follow-ups, not in this change: answer simple fact questions (status, dates, amounts) from a code template with
  the model only for wording; try `qwen2.5:3b` as the live-path model in `add-model-router`, measured on a new
  test set.

## Migration Plan

1. `uv add cryptography`, then `make db-migrate` (0007).
2. Generate `CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY` and `CUSTOMER_ID_HASH_SALT` into `.env` (never into
   `.env.example`).
3. `uv run tokensaver tenants create-signing-secret <tenant>` for each tenant whose backend will sign. Give the
   printed secret to that tenant over a secure channel.
4. The tenant's backend adds the three headers. Set `CUSTOMER_SIGNING_ENABLED=true` and restart.

Rollback: set `CUSTOMER_SIGNING_ENABLED=false` (customer headers then get 401, and live requests naming an id still
get the sign-in answer), or redeploy the previous version and `alembic downgrade 0006`. The downgrade refuses
while `fixed` rows exist; archive or delete them first.
