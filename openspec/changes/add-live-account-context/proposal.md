# Proposal: add-live-account-context

## Why

`add-live-data-bypass` keeps live requests (one customer's own order, refund, invoice, payment or account state)
away from every response cache, but the model still answers them blind: it has no account data, so it can only
guess or deflect. The gateway already has the pieces to answer them properly: the `AccountService` interface, the
seeded `MockAccountService`, `render_customer_block` and a customer-data slot after the cacheable prefix. What is
missing is a customer id the gateway can trust and a lookup that can never show one customer another customer's
data. This change adds both, and an eval that proves zero cross-customer leaks.

## What Changes

- **Signed customer identity.** The tenant's backend, never the chat text, names the customer with three headers:
  `X-Customer-Id`, `X-Customer-Timestamp` (Unix seconds) and `X-Customer-Signature`, the lowercase hex
  HMAC-SHA256 of `<customer id>.<timestamp>` under the tenant's signing secret. The gateway compares signatures in
  constant time (`hmac.compare_digest`) and accepts a timestamp at most 5 minutes from its clock, either way.
  A wrong signature, a stale or future timestamp, a partial header set or a malformed id is rejected with
  **401 `invalid_customer_signature`** on any request, live or static, with no lookup and no LLM call.
- **Signing secrets per tenant.** `tokensaver tenants create-signing-secret <name>` and
  `tokensaver tenants rotate-signing-secret <name>` generate a 256-bit secret and print it once. The gateway
  stores it encrypted (AES-256-GCM) under a master key from `.env`, plus a SHA-256 fingerprint the CLI shows. A
  database dump alone reveals no secret, and the secret is never logged. (Verifying an HMAC needs the secret
  itself, so a one-way hash cannot work here; design decision 2 explains.) Customer signing is off by default
  (`CUSTOMER_SIGNING_ENABLED=false`). Turned on, the gateway refuses to start without the encryption key and the
  customer-id hash salt.
- **Live answers from the customer's own records.** For a live request with a verified customer:
  - Every lookup goes through `AccountService.records(customer_id)`. An order, refund or invoice id in the
    conversation (`O-…`, `R-…`, `INV-…`) is looked up only among that customer's records, never with a global
    `order(id)` lookup. If any named id is not on the account (another customer's, or none at all), the reply is
    the fixed answer "I can't find that on your account": the same text, path and timing whether or not the id
    exists, so nothing leaks about existence.
  - **Data minimisation.** Only the records the question needs go into the prompt: the named records (and the
    order a named refund or invoice belongs to), or else the record kinds that keyword rules derive from the
    question's live intent (orders, refunds, invoices). They are rendered with `render_customer_block` into the
    variable part, just before the last user message, never into the cacheable prefix.
  - The chosen sections and why they were chosen (`named_ids`, `keywords` or `fallback`) are logged in the
    request log and in one INFO line, with no account data.
  - A fixed gateway instruction leads the customer-data block: answer only from the given account facts; never
    guess a status, amount or date. Whether something is on the account is decided in code, never by the model
    (revised during apply, 2026-12-27).
- **Fixed answers, no LLM call, zero projected cost:**
  - "please sign in to see your account details": a live request that names an order, refund or invoice id (the
    identifier rule) with no verified customer;
  - "I can't find that on your account": a named id that is not on the customer's account;
  - "I don't see any refunds on your account" (naming the kinds): a question without ids whose asked kinds all
    have no records (added during apply, 2026-12-27);
  - a fixed apology when `AccountService` raises or exceeds `ACCOUNT_LOOKUP_TIMEOUT_S`. This also increments
    `account_lookup_errors_total`.

  Each comes as a normal `chat.completion`, or as SSE chunks when streaming. Its row has route `fixed`, zero
  tokens and a projected cost of 0.
- **Classified, fail-safe and non-English live requests without a customer** are still answered by the model, as
  today. They now carry a fixed instruction that forbids stating any specific order, refund, payment, invoice or
  account fact and suggests signing in for account questions. A broken classifier therefore never turns every
  answer into "please sign in". Classified requests were moved here during apply (2026-12-27): the classifier
  flags 42% of static validation questions live, which would have given those the sign-in text.
- **Never cached, never logged.** The live path never reads or writes a response cache: the existing `CacheGate`
  covers answers from the model, and fixed answers never reach a cache. Account data and customer ids never
  appear in logs or in the request log. A row holds `customer_hash`, an HMAC-SHA256 of the tenant and customer id
  under `CUSTOMER_ID_HASH_SALT`, plus `account_outcome` (`answered`, `signed_out`, `sign_in`, `not_found`, `no_records`, `unavailable`). A
  customer-signature rejection also gets a row: route `fixed`, status `refused`, cost 0.
- **Eval, no judge.** 100 deterministic live questions over seeded mock customers, split into 50 dev and 50
  test. No customer and no question template is in both splits, and each split includes questions that match no
  record keyword. Each case has an expected fact (status, amount or date) or the expected not-found answer for
  another customer's id or an unknown id. The checks: each answer holds its expected fact, and neither the answer
  nor the prompt sent to the model holds another customer's identifiers.
  - **Dev** (prompt and instruction tuning allowed):
    - `make eval-fast` runs it with the provider mocked: 0 leaks and at least 95% facts correct;
    - a pytest test marked `ollama` runs it on `LARGE_MODEL` at temperature 0. It is report-only and fails only on
      a leak.
  - **Test** (read once): `make eval-live-account-test` runs it mocked, then on `LARGE_MODEL` at temperature 0.
    It passes only with 0 leaks in both runs and at least 95% facts correct on the real model. The result is
    recorded, pass or fail, and a second run refuses. Nothing is tuned on test results.
- **Minimal eval runner.** `tokensaver.evals.run`, which `make eval-fast` already calls but which does not exist
  yet, gets only the `pr` suite. Live queries are signed as seeded customers. Fixed answers are reported on their
  own rows and never counted as cache hits or cost savings: a $0 sign-in answer must not inflate the savings.
- **BREAKING (behaviour):** a live request naming an order, refund or invoice id with no verified customer now
  gets the sign-in answer instead of a model answer. A request with partial or wrong customer headers now gets 401.

## Capabilities

### New Capabilities

- `customer-identity`: trusting a customer id only from a tenant-signed header set (signature format, 5-minute
  window, constant-time check, 401 on failure), per-tenant signing secrets (encrypted storage, create and rotate
  CLI, never logged), and the startup checks of `CUSTOMER_SIGNING_ENABLED`.
- `live-account-context`: answering live requests from the verified customer's own records. It covers
  customer-scoped lookup, the no-existence-leak "not found" answer, record selection by live intent, rendering
  after the prefix, the account-facts and no-account-facts instructions, the fixed answers, the lookup timeout and
  error metric, no caching, no account data or customer ids in logs, logging the chosen sections, and the
  live-account eval (dev/test split, mocked dev eval, real-model dev run, read-once test gate).
- `eval-runner`: the eval command, which runs the `pr` suite only for now, signs live queries as seeded customers,
  and keeps fixed answers out of cache-hit and savings figures. `add-eval-harness` extends it.

### Modified Capabilities

- `live-data-bypass`: "Live requests bypass response caches" now covers fixed answers. Its fixed-answer scenario
  uses a request naming an id, which without a customer now gets the fixed sign-in answer instead of a provider
  answer.
- `cost-accounting`: adds the `fixed` route (no provider call, zero tokens, projected cost 0) and the
  `account_outcome` and `customer_hash` columns of the request log.

## Impact

- **Depends on:** `add-proxy-baseline` (gateway, errors), `add-cost-accounting` (request log, projected cost),
  `add-tenant-key-rotation` (tenants CLI, `tenants` table), `add-prompt-caching` (`build_layout`, stable prefix),
  `add-live-data-bypass` (`LiveDecision`, `CacheGate`, the identifier rule, `tokensaver.accounts`).
- **Used by later changes:**
  - `add-semantic-cache` plugs a real cache into `CacheGate` and must keep fixed answers out of it;
  - `add-guardrails` refuses requests about someone else's data in plain words. This change only refuses ids that
    are not on the caller's account;
  - `add-observability` exports `account_lookup_errors_total` and `account_fixed_answers_total`;
  - `add-eval-harness` grows `tokensaver.evals.run` (the nightly and final suites, Colab judging).
- **Code:**
  - new `src/tokensaver/identity/` (signature check, secret cipher, customer hash) and
    `src/tokensaver/accounts/context.py` (selection, fixed answers, instructions, lookup with timeout);
  - new `src/tokensaver/evals/run.py` and `src/tokensaver/evals/live_account.py`;
  - changes to `gateway/proxy.py`, `gateway/services.py`, `gateway/app.py`, `gateway/errors.py`, `tenants/`,
    `cli.py`, `settings.py`, `accounting/` (route `fixed`, new columns);
  - Alembic migration `0007` (tenant signing-secret columns; request-log `account_outcome`, `account_sections`,
    `account_selection` and `customer_hash`; route `fixed`);
  - a new Makefile target, `eval-live-account-test` (the read-once test gate).
- **API:** three optional request headers on `POST /v1/chat/completions`; a new 401 error code
  `invalid_customer_signature`; new response content for fixed answers. The OpenAI request and response shapes are
  unchanged.
- **New env vars:**
  - `CUSTOMER_SIGNING_ENABLED` (default `false`);
  - `CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY` (32 random bytes, base64; set only in `.env`, empty in `.env.example`);
  - `CUSTOMER_ID_HASH_SALT` (at least 32 characters; set only in `.env`, empty in `.env.example`);
  - `ACCOUNT_LOOKUP_TIMEOUT_S` (default `0.5`);
  - `ACCOUNT_SERVICE_SEED` (default `7`) and `ACCOUNT_SERVICE_CUSTOMERS` (default `50`), for the mock service the
    gateway builds.
- **New dependency:** `cryptography` (AES-256-GCM for the stored signing secrets). It is not in `uv.lock` today;
  `uv add cryptography` adds it (pure wheels for macOS arm64, no build step).
- **New files:**
  - `config/live_account_records.yaml` (keywords that map a question to record kinds);
  - `evals/datasets/live_account_dev.jsonl` and `evals/datasets/live_account_test.jsonl` (50 cases each,
    generated from the mock service, fake data only);
  - `evals/reports/live_account.md` (dev runs) and `evals/reports/live_account_test_result.json` (the recorded
    test gate);
  - `scripts/build_live_account_eval.py` and `scripts/eval_live_account_test.py`.

  No new folders besides `src/tokensaver/identity/`.
- **Cost:** none. Fixed answers make no provider call. The eval's mocked run needs no Ollama, and its real-model
  run uses local Ollama only.

## Out of scope

- A real account system, or one account backend per tenant: every tenant shares the gateway's one
  `MockAccountService`, and customer ids are not namespaced per tenant.
- Refusing questions about another person's data in plain words ("my wife's order"): that is `add-guardrails`.
  Here, ids that are not on the caller's account get the fixed not-found answer, and the model sees only the
  caller's records.
- A grace period for the previous signing secret after rotation (like `tenants rotate`, the old secret stops at
  once), nonce-based replay protection inside the 5-minute window, and asymmetric signatures.
- A multi-class live-intent classifier. Record kinds come from keyword rules; improving them belongs with
  `improve-live-data-classifier`.
- Localised fixed answers; they are English only.
- Everything in the eval runner beyond the `pr` suite: the nightly and final suites, replay, Colab judging and
  multi-run statistics (`add-eval-harness`, which must keep this change's rules on signed live queries and on
  fixed answers in savings).
- Caching real-model eval generations in `data/llm_cache/`: live answers are never cached, so the `ollama` dev
  run regenerates its 50 answers each time.
