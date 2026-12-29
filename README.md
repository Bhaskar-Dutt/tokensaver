# TokenSaver

An OpenAI-compatible gateway that sits between a customer-support chatbot and its LLM provider, built to cut LLM
cost without losing answer quality. It runs entirely on local models through Ollama and spends no money. See
`CLAUDE.md` for the project rules and `openspec/` for the specs.

**Current state:** the baseline proxy. Every request goes to the large model (`LARGE_MODEL`). This is the
large-model-only baseline that later savings (caching, routing, compression) are measured against. Every
request is logged with its tokens and its projected cost at Claude list prices.
Every request is also classified as live data (needs one customer's own data) or static; a live request will never
touch a response cache (see [Live-data bypass](#live-data-bypass)). No response cache exists yet.
A live request from a customer that the tenant's backend has signed for is answered from that customer's own
account records (seeded fake data for now); see [Live account answers](#live-account-answers).
A support knowledge base (`knowledge/`, see below) is written and reviewed: all 29 concepts are verified. The gateway
does not use it yet.

## Quickstart

Needs Docker, [uv](https://docs.astral.sh/uv/), and Ollama with the models pulled
(`ollama pull llama3.2:3b`, `ollama pull llama3.2:1b`).

```bash
cp .env.example .env                    # no secrets needed
make up                                 # Redis + PostgreSQL
make db-migrate                         # create the tables
uv run tokensaver tenants create dev    # prints the API key once; store it
make run                                # gateway on http://localhost:8000
```

`make run` starts the gateway with `HF_HUB_OFFLINE=1`, so loading the embedding model (`EMBEDDING_MODEL`) makes
no call to the Hugging Face Hub. The model must therefore already be downloaded; `make data` does that, since the
data scripts run without the flag. If it is missing, the gateway still starts, but logs a warning and treats every
request as live data (uncached). Logging for `make run` comes from `config/logging.yaml`.

Point any OpenAI client at it. Only `base_url` and the key change:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="ts_...")
reply = client.chat.completions.create(
    model="ignored",  # the baseline always uses LARGE_MODEL
    messages=[{"role": "user", "content": "Where is my order?"}],
)
print(reply.choices[0].message.content)
```

Or with curl:

```bash
curl -s localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer ts_..." -H "Content-Type: application/json" \
  -d '{"messages": [{"role": "user", "content": "Hi"}], "stream": true}'
```

## Endpoints

| Endpoint | Auth | What it does |
|---|---|---|
| `POST /v1/chat/completions` | `Authorization: Bearer <key>` | OpenAI chat completions, non-streaming or SSE (`"stream": true`) |
| `GET /v1/usage` | `Authorization: Bearer <key>` | The caller's tokens and projected cost at Claude list prices, per UTC day (see [Usage and projected cost](#usage-and-projected-cost)) |
| `GET /healthz` | none | Checks Redis, PostgreSQL and Ollama. Returns 200 `{"status": "ok", ...}` or 503 `{"status": "degraded", ...}` |

How a chat request is handled:
- **Model:** the client's `model` is replaced by `LARGE_MODEL`. The response's `model` field names the model that
  answered.
- **Output cap:** `max_tokens` (or `max_completion_tokens`) is capped at `MAX_OUTPUT_TOKENS`. A request without
  one gets the cap.
- **Other parameters:** any other OpenAI parameter (`temperature`, `stop`, ...) is forwarded unchanged.
- **Deadline:** each request has `REQUEST_TIMEOUT_S` in total, including the retry and the whole stream.
- **Model loading:** if Ollama reports it is still loading (HTTP 503, or the connection is refused), the gateway
  waits `MODEL_LOADING_RETRY_DELAY_S` and retries once, but only before any output has been sent.
- **Streams:** a streaming response starts only once the first chunk exists, so early failures still get a real
  status code. A failure after that ends the stream with a final `data: {"error": ...}` event and no `[DONE]`.
- **Usage in streams:** as with OpenAI, the final usage-only chunk (empty `choices`) is sent only when the request
  sets `"stream_options": {"include_usage": true}`. The gateway always records usage itself.
- **Request id:** every response carries an `X-Request-ID` header, a new UUID per request. A client-supplied
  `X-Request-ID` is ignored and replaced. The same id is the `request_id` of the request's log row.
- **Spend guard:** every call to a paid provider passes one guard first, the retry included. While
  `MAX_SPEND_USD=0` it refuses with 503 `provider_disabled` before the provider is called, and the request is
  logged with status `refused`. Local Ollama models are never blocked.

## Errors

Every error uses OpenAI's shape, `{"error": {"message", "type", "param", "code"}}`, so OpenAI clients raise their
usual exception types.

| Status | `type` | `code` | When |
|---|---|---|---|
| 400 | `invalid_request_error` | null (`param` names the field) | the request body is invalid, or Ollama rejected it |
| 401 | `invalid_request_error` | `invalid_api_key` | the key is missing, unknown or revoked |
| 403 | `permission_error` | null | `GET /v1/usage?tenant=` names another tenant |
| 404 | `not_found_error` | null | unknown route |
| 500 | `server_error` | null | an unexpected gateway error (the response still has `X-Request-ID`) |
| 502 | `provider_error` | `upstream_<status>` | any other Ollama failure |
| 503 | `model_loading` | null | still loading after the single retry |
| 503 | `provider_disabled` | null | the spend guard refused a paid provider (`MAX_SPEND_USD=0`) |
| 504 | `timeout` | null | no answer within `REQUEST_TIMEOUT_S` |

## Usage and projected cost

This project spends no money: every cost below is a **projected cost at Claude list prices**. Token counts are
priced with `config/prices.yaml`, where each local model is priced as the Claude model it stands in for
(`PRICE_PROFILE`; `llama3.2:3b` stands in for `claude-sonnet-5-5`). The gateway refuses to start if
`LARGE_MODEL` has no stand-in or prices in the profile.

### Request log

Every authenticated chat request writes one row to the PostgreSQL `request_log` table, streamed or not. A request
rejected with 401 is not logged. No column holds message or completion text.

| Field | Meaning |
|---|---|
| `request_id` | the response's `X-Request-ID`; unique, so a request is never logged twice |
| `tenant_id`, `created_at`, `latency_ms` | who, when the request arrived (UTC), and how long it took in total |
| `model`, `stand_in_model`, `price_profile` | the local model, the Claude model it was priced as, and the price profile |
| `input_tokens`, `output_tokens` | the provider's exact token counts (or estimates, see `usage_estimated`) |
| `cached_input_tokens`, `cache_write_input_tokens` | the part of `input_tokens` that the projected Claude prompt cache read or wrote (see [Prompt caching](#prompt-caching)); never more than `input_tokens` together |
| `prefix_hash` | SHA-256 of the request's stable prompt prefix; empty when the request had none |
| `usage_estimated` | `true` when the provider never reported usage (the client disconnected, the stream failed midway, or an answer came without a `usage` object): tokens are then ceil(characters / 3.5) of the messages and of the text the client received |
| `projected_cost_usd` | projected cost at Claude list prices; always 0 for a cache hit |
| `route`, `cache_hit`, `stream` | `large` / `small` / `cache` / `fixed`, whether the cache answered, and whether the client streamed. `fixed` is a [fixed answer](#live-account-answers) or a rejected customer signature: no provider call, zero tokens, projected cost 0, and never a cache hit |
| `status`, `error_type` | `ok`, `error`, `cancelled` (client disconnected) or `refused` (spend guard, or a rejected customer signature with `invalid_customer_signature`), plus the OpenAI error type the client got |
| `live_data`, `live_score`, `live_reason` | the [live-data](#live-data-bypass) decision; the classifier's score, empty unless the classifier decided; and why: `classified`, the rule that fired (`identifier`, `non_english`) or the fail-safe cause. Never the message text or a matched identifier; empty in rows written before `add-live-data-bypass` |
| `account_outcome` | for a live request: `answered` (from account data), `signed_out` (no customer, model told to state no account facts), `sign_in`, `not_found`, `no_records` or `unavailable` (fixed answers); empty for static and rejected requests |
| `account_sections`, `account_selection` | the record kinds put in the prompt (`orders,refunds,invoices` order) and the rule that chose them: `named_ids`, `keywords` or `fallback`. Never an id, status, amount or date |
| `customer_hash` | HMAC-SHA256 of `<tenant id>:<customer id>` under `CUSTOMER_ID_HASH_SALT`, for a verified customer; the customer id itself is never stored or logged |

A failed write never fails the request: it is logged at ERROR level with the request id. A write that takes
longer than `USAGE_WRITE_TIMEOUT_S` is abandoned; its ERROR entry carries the request id and the unsaved usage,
and the `usage_write_timeouts_total` counter rises by one.

Rows written before migration 0003 (2026-12-18) have no `prefix_hash`, 0 `cache_write_input_tokens`, and
`cached_input_tokens` as Ollama reported them for its own memory cache. From migration 0003 on, both cache counts
follow Claude's prompt-caching rules.

### `GET /v1/usage`

```bash
curl -s "localhost:8000/v1/usage?from=2026-12-14&to=2026-12-15" -H "Authorization: Bearer ts_..."
```

| Parameter | Default | Meaning |
|---|---|---|
| `from` | first day of the current UTC month | first UTC day, `YYYY-MM-DD`, inclusive |
| `to` | today (UTC) | last UTC day, inclusive; at most 366 days after `from` |
| `tenant` | the caller | optional; must name the caller's own tenant, otherwise 403 `permission_error` |

```json
{
  "object": "usage_report",
  "tenant": "dev",
  "from": "2026-12-14",
  "to": "2026-12-15",
  "timezone": "UTC",
  "cost_basis": "projected at Claude list prices",
  "currency": "USD",
  "days": [
    {"date": "2026-12-14", "requests": 2, "estimated_requests": 0, "input_tokens": 10,
     "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 3,
     "projected_cost_usd": 5e-05},
    {"date": "2026-12-15", "requests": 0, "estimated_requests": 0, "input_tokens": 0,
     "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 0,
     "projected_cost_usd": 0.0}
  ],
  "total": {"requests": 2, "estimated_requests": 0, "input_tokens": 10, "cached_input_tokens": 0,
            "cache_write_input_tokens": 0, "output_tokens": 3, "projected_cost_usd": 5e-05}
}
```

Every day in the range is listed, with zeros on days without requests. An empty value (`?tenant=&from=&to=`)
counts as absent. A malformed date, `from` after `to`, or a
range over 366 days returns 400 `invalid_request_error` naming the parameter in `param`.

## Prompt caching

Claude bills a repeated prompt prefix at its cache-read price (0.05× input on Sonnet 5.5). The gateway shapes every
prompt so that a provider with prompt caching can reuse it, and projects what Claude's cache would bill. All of it
is a **projected cost at Claude list prices**: Ollama's own memory cache plays no part in the numbers.

**Put fixed instructions first.** The stable prefix is the request's `tools`, then its leading `system` and
`developer` messages (and, from `add-grounded-answers`, the gateway's knowledge context block). Everything after
that is the variable part. The gateway never reorders messages, so a system message after the first user message
is not part of the prefix. Any byte change in the prefix makes it a new prefix: keep timestamps, ids and other
per-request text out of the system prompt.

**What is projected**, per stand-in model and prefix (`prefix_hash` in the request log):

| Situation | Log row | Priced at |
|---|---|---|
| no readable cache entry for the prefix | `cache_write_input_tokens` = the prefix's tokens | `cache_write` (`PROMPT_CACHE_TTL=5m`, 1.25× input) or `cache_write_1h` (`1h`, 2× input) |
| a readable entry exists | `cached_input_tokens` = the prefix's tokens | `cache_read` |
| prefix under 512 tokens (`min_cache_tokens` in `config/prices.yaml`) | both 0 | `input` |

- An entry becomes readable only once the writing request's response starts (its reply arrives, or its stream's
  first chunk). Requests that start before then, such as two simultaneous first requests, are all writes, as
  Claude bills them. A request that fails before its response starts caches nothing.
- An entry lives `PROMPT_CACHE_TTL` from the start of the request that wrote or last read it. Every read restarts
  that lifetime.
- `PROMPT_CACHE_SCOPE=workspace` (the default) shares entries among all tenants, like one Claude workspace that
  serves every tenant. `tenant` keeps them apart. Real Claude caches are isolated per organization and per
  workspace: requests in one workspace never read another's entries.

Worked example (`claude-sonnet-5-5`; a 600-token prefix, 32 more input tokens, 10 output tokens):

| Request | Input / cache write / cache read / output | Projected cost |
|---|---|---|
| first | 32 / 600 / 0 / 10 | $0.001664 |
| one minute later | 32 / 0 / 600 / 10 | $0.000224 |
| either, without prompt caching | 632 / 0 / 0 / 10 | $0.001364 |

**Prefix token counts.** Ollama has no tokenize endpoint, so the first request with a new prefix makes one extra
local call with only the prefix (`max_tokens=1`) to count its tokens exactly. A prefix of tools alone, with no
system message, is not counted and so never cached. The count is kept in Redis for 7 days
after its last use, and that call also warms Ollama's own cache for the real request. Prefixes too short in bytes to
reach 512 tokens are never counted.

**Failures never fail a request.** If Redis does not answer within `PROMPT_CACHE_TIMEOUT_S`, or the prefix count
fails, the request is served uncached (the prefix hash is still logged). A WARNING with the request id is logged
and the in-process counter `prompt_cache_projection_failures_total` rises by one, next to
`usage_write_timeouts_total`. Both are exported in `add-observability`.

## Live-data bypass

Some questions need one customer's own data ("where is my order", "why was I charged twice"). Others have the same
answer for everyone ("what is your refund policy"). An answer of the first kind must never be served from a cache to
someone else. So the gateway classifies every chat request as **live** or **static** before it does anything else,
and a live request is never read from or written to a response cache.

**Labels.** `config/live_data_intents.yaml` maps Bitext's 27 intents. 9 are live: `cancel_order`, `change_order`,
`track_order`, `track_refund`, `delivery_period`, `get_refund`, `check_invoice`, `get_invoice` and `payment_issue`.
The other 18 are static: policy, how-to and account-management questions such as `check_refund_policy`,
`recover_password` and `change_shipping_address`. Each ambiguous intent carries a one-line reason.

**How a request is decided.**

1. **Rules**, on every user message, before any scoring. An identifier makes the request live: an order, account,
   invoice or tracking number, an email address, or an id such as `C-0042` or `#123`. So does another language:
   langdetect reads the message as non-English, and fewer than half its words are in
   `models/live_data/english_vocabulary.json`, which is built from train queries only.
2. **Classifier.** Otherwise every user message is scored by a logistic regression on bge-small embeddings, using the
   gateway's one shared encoder. The request is live if its highest score reaches the threshold.
3. **Fail safe.** When the decision cannot be made, the request is live with no score, is still answered, and a
   warning names the cause. The causes: no `EMBEDDING_MODEL`; a model file or vocabulary that is missing or
   unreadable; a model trained on another embedding model; no user text; an error; or scoring slower than
   `LIVE_DATA_TIMEOUT_S`. A wrong "live" costs a cache hit. A wrong "static" could show one customer another
   customer's answer.

**The response-cache gate.** The gateway reaches response caches only through `CacheGate` (`tokensaver.cache`),
which never calls the cache for a live request. Static requests without streaming are looked up and stored.
Streaming requests never use a response cache. No response cache exists yet (`NullResponseCache`); the first comes
with `add-semantic-cache`. The projected prompt cache is not a response cache, so it applies to live requests too.

**Customer data goes after the cacheable prefix.** One customer's orders, payments, refunds, invoices or account
details go into the prompt just before the last user message, so they never change the stable prefix or its hash.
The prompt layout already supports this (`customer_block`). The gateway doesn't fetch customer data yet; that is the
planned `add-live-account-context`.

**Mock account service.** `tokensaver.accounts.MockAccountService(seed, customers=50)` generates fake customers,
orders, refunds and invoices from a seed: the same seed gives the same records everywhere. Names come from a list
of made-up names, emails end in `@example.com`, and dates count from a fixed day, never the clock. It holds no real
customer data. It answers live queries in tests and demos, and `render_customer_block` turns one customer's records
into a prompt block.

**Training.** The classifier trains on `queries_train` and is validated on `queries_validation`. It also uses
1,041 synthetic queries: 832 train and 209 validation, 517 live and 524 static. llama3.2:3b wrote them in 21
categories that set questions about the asker's own records against general questions on the same topics. Their
data card is `data/synthetic/README.md`, and the reviewer's decisions are in `config/live_data_synthetic_review.yaml`.
Training never reads a test split. The one exception: to drop near-duplicates, the synthetic generation looks up
the cached vectors of `queries_test` and `replay_test`, and records only counts. Each grid setting (C × synthetic
weight) is measured at its own threshold for 99% live recall on Bitext validation. Of the settings that pass every
recall gate, the most precise one is chosen. The model file `models/live_data/classifier.json` stores the
threshold, 0.2111; `LIVE_DATA_THRESHOLD` overrides it.

**Hard cases.** Bitext is templated, so its scores are optimistic. Two hand-checked sets of hard cases are evaluated
separately, including pairs such as "what is your refund policy" (static) and "where is my refund" (live). Neither
is ever used to train or tune.
- The dev set, `evals/datasets/live_data_hard_cases_dev.jsonl` (100 cases: 53 live, 47 static), is reported only.
- The test set (102 cases: 50 live, 52 static) is written and reviewed by the human reviewer, in a fresh session
  that has never seen the dev set. Once the review record matches the file, the eval applies a 95% live-recall
  floor. It also fails if any test case near-duplicates a training query (cosine 0.98 or more).

**Results** (`make eval-live-data`, threshold 0.2111; full report in `evals/reports/live_data.md`):

| Set | Live recall | Precision | Gate |
|---|---|---|---|
| Bitext validation (2,488 static, 1,225 live) | 99.0% | 53.4% | 99%: pass |
| Synthetic validation (111 static, 98 live) | 99.0% | 62.6% | 97%: pass |
| Dev hard cases (47 static, 53 live) | 98.1% | 71.2% | reported |
| Test hard cases (52 static, 50 live) | 98.0% | 59.8% | 95%: pass |

The classifier also calls 47.8% of Arena validation prompts live; this is reported for information. See
[Known limitations](#known-limitations) for what the low precision costs.

**Commands.**

```bash
make data-live-vocabulary  # the English vocabulary of the non-English rule (from train queries)
make data-live-synthetic   # the synthetic queries (needs Ollama; every response cached in data/llm_cache/)
make train-live-data       # train on the committed splits; writes models/live_data/classifier.json
make eval-live-data        # validation gates, dev and test hard cases; writes evals/reports/live_data.md
```

`make run` starts the gateway with `HF_HUB_OFFLINE=1`, so the embedding model must already be downloaded (`make data`
does this). If it is missing, every request is live.

## Live account answers

A live request is answered from the customer's own records only when the tenant's **backend** says who the
customer is. The gateway never takes a customer id from the chat text.

**Signed customer headers.** The tenant's server adds three headers to the chat request:

| Header | Value |
|---|---|
| `X-Customer-Id` | the customer id, matching `[A-Za-z0-9_-]{1,64}` |
| `X-Customer-Timestamp` | Unix seconds when the server signed; accepted within 5 minutes of the gateway's clock |
| `X-Customer-Signature` | lowercase hex HMAC-SHA256 of `<customer id>.<timestamp>`, keyed with the tenant's signing secret |

A bad or expired signature, a malformed id, only some of the headers, or customer headers while
`CUSTOMER_SIGNING_ENABLED=false` (or for a tenant without a signing secret) get **401**
`invalid_customer_signature`, static questions included. Signatures are compared in constant time. With no customer
headers at all, the request simply has no customer.

**Signing secrets.** Each tenant gets its own, from the CLI (see [Tenants](#tenants)). It is printed once, as
URL-safe base64 of 32 bytes, with its SHA-256 fingerprint. The database keeps it only encrypted with AES-256-GCM
under `CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY`, which lives in `.env` only. The gateway refuses to start with
`CUSTOMER_SIGNING_ENABLED=true` and no encryption key or hash salt. Secrets, signatures and the key are never logged.

**What a live request gets.**

| Request | Answer |
|---|---|
| live, names an identifier (an order, invoice or tracking number, an email...), no customer | fixed: "Please sign in to see your account details." |
| live otherwise (classifier, fail-safe, non-English), no customer | the model, told not to state any order, refund, payment, invoice or account fact and to suggest signing in |
| verified customer, the account service fails or takes longer than `ACCOUNT_LOOKUP_TIMEOUT_S` | fixed: "Sorry, I can't reach your account details right now. Please try again in a few minutes." (`account_lookup_errors_total`) |
| verified customer, names an order, refund or invoice id that is not theirs or does not exist | fixed: "I can't find that on your account." (the same response either way) |
| verified customer, no ids, and every kind the question asks about is empty | fixed: "I don't see any refunds on your account." (naming the kinds) |
| verified customer otherwise | the model, with only the records the question needs and an instruction to answer only from them |

Every "is it on the account?" decision is made in code; the model is called with account data only when the
records exist. Fixed answers make no model call, cost 0, stream as SSE when asked, and are never counted as cache
hits or savings. **BREAKING:** a live request that names an identifier and has no verified customer now gets the
sign-in answer instead of a model answer.

**Which records.** Named ids give those records (plus each named refund's or invoice's order). Without ids, the
keyword lists in `config/live_account_records.yaml` pick the kinds; with no keyword match, the customer's orders.
The customer's name and email are never sent. The records go in one system message just before the last user
message, after the cacheable prefix. Live answers are never cached, and no log line or request-log column holds a
customer id, record id or account fact: only the customer hash and the chosen sections.

**The live-account eval.** `scripts/build_live_account_eval.py` writes 100 questions over 200 seeded customers,
split into 50 dev and 50 test with disjoint customers and question templates (`evals/datasets/`). Each expects a
status, amount or date, or the not-found answer; every answer and every prompt is checked for other customers'
identifiers (a hard gate). Dev is for tuning; the test split is read once.

| Run | Split | Command | Gates |
|---|---|---|---|
| mocked provider | dev | `make eval-fast` | 0 leaks, at least 95% facts correct |
| `LARGE_MODEL`, temperature 0 | dev | `make test-ollama` | 0 leaks (facts reported) |
| mocked, then `LARGE_MODEL` | test | `make eval-live-account-test`, once | 0 leaks in both, at least 48 of 50 on the real model |

Reports: `evals/reports/live_account.md` (case ids only, with every instruction revision and its dev figures) and,
once the gate has run, `evals/reports/live_account_test_result.json`. The gate refuses to run again while that file
exists.

## Tenants

```bash
uv run tokensaver tenants create <name>                 # new tenant; prints its key once
uv run tokensaver tenants revoke <name>                 # the key stops working immediately
uv run tokensaver tenants rotate <name>                 # new key, printed once; the old key stops working immediately
uv run tokensaver tenants rotate <name> --reactivate    # the same for a revoked tenant, which becomes active again
uv run tokensaver tenants create-signing-secret <name>  # its customer-signing secret; printed once, stored encrypted
uv run tokensaver tenants rotate-signing-secret <name>  # a new one, printed once; the old one stops verifying now
```

The signing-secret commands need `CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY` in `.env`, and refuse a second
`create-signing-secret` for the same tenant.

Keys are `ts_` plus 32 random bytes. Only their SHA-256 digest is stored, in the PostgreSQL `tenants` table.

`rotate` keeps the tenant's id, so its request log and usage report stay attached. A revoked tenant may have been
revoked on purpose, so `rotate` refuses it unless `--reactivate` is given. Without the flag, and for an unknown
tenant, it exits with status 1 and changes nothing. The new key is printed only on standard output, never logged.

Each tenant row records in `key_rotated_at` (UTC) when its current key was issued: `create` sets it to the creation
time and `rotate` to the rotation time; `revoke` leaves it alone. No command shows it yet; read it with SQL, for
example `SELECT name, key_rotated_at FROM tenants;`.

## Knowledge base

`knowledge/` is the support knowledge base: an [OKF 0.3](.claude/skills/okf-generate/SKILL.md) bundle of 4 policies
and 25 procedures written from the answers in the Bitext customer support dataset. The gateway does not read it
yet; `add-grounded-answers` will answer from it.

**Source and licence.** `make data-bitext` downloads `bitext/Bitext-customer-support-llm-chatbot-training-dataset`
with the Hugging Face `datasets` library (a dev dependency) at a pinned revision into `data/raw/bitext/`, which is
not committed: a Parquet file and `REVISION` (the full commit hash, row count, intents, categories and licence).
`uv run python scripts/bitext_digest.py` then writes one digest per intent (`data/raw/bitext/digests/`, the
material the concepts are written from) and the committed evidence file `tests/fixtures/bitext_evidence.json`
(every number and `{{...}}` placeholder in each intent's answers). The dataset is licensed CDLA-Sharing-1.0, and
the concepts derived from it are shared under the same licence, as `knowledge/NOTICE` states. `knowledge/log.md`
records the exact commit hash the bundle was written from.

**Layout.** One `Procedure` in `procedures/` for each intent whose answers give steps, and one `Policy` in
`policies/` for each category whose answers state rules (refunds, payment methods, delivery, customer support).
Each rule is stated in one place, its policy: procedures hold only steps and link to the policy they depend on.
`check_refund_policy` and `contact_customer_service` have no procedure, because their answers are only the rule;
their policies cite them instead.

**Placeholders and the facts check.** Bitext answers give store details as placeholders, such as
`{{Order Number}}` or `{{Customer Support Phone Number}}`. Concepts keep them exactly as the answers spell them
and set no store-specific terms: no fees, time limits, amounts, hours or contact details of their own.
`tokensaver.okf.unsupported_facts(concept, evidence)` reports any number (in digits or words; numbered-list
markers are ignored) or placeholder that the answers of the concept's cited intents do not contain. The bundle
tests run it on every concept.

**Provenance.** Right after writing a concept, its author stamps it:

```bash
uv run python scripts/okf_stamp.py --model <model ID> knowledge/procedures/<name>.md
```

This adds `generated.by` (`claude-code/<model>`), `generated.at` (IST, `+05:30`) and `stale_after`, 90 days
later. `--model` is required and names the model that wrote the concept; the writing session passes its own model
ID. A missing or empty `--model`, or one containing spaces or `/`, is refused and no file changes; so is a file
that already has `generated`, `stale_after` or `verified`.

**Review workflow.** No concept is used until a human has read and verified it:

```bash
uv run tokensaver okf verify procedures/cancel-order --by <your-name>   # after reading the concept
uv run tokensaver okf unverify procedures/cancel-order                  # withdraw, or after a rename or delete
```

- Both commands are interactive: you confirm by typing the concept id. Without a terminal they refuse and change
  nothing. `--bundle` defaults to `knowledge`.
- `verify` adds a `verified` entry by `human:<your-name>` to the concept and records the hash of its body in
  `knowledge/verified.lock`. Commit both.
- A concept is usable (`tokensaver.okf.is_usable(concept, now)`) only if it has a `human:` verification no older
  than its `generated.at`, its body hash equals the locked hash, its `status` is `stable` (no `status` counts as
  stable; `draft` and `deprecated` are not usable), and `now` is before `stale_after`.
- Any edit to a verified concept's body makes it unusable until it is verified again. The hash covers the body
  only, with line endings, trailing spaces and blank lines at either end normalized; frontmatter edits do not
  change it.
- `stale_after` is the 90-day review cycle. After a review, update `stale_after` by hand (a frontmatter edit,
  which keeps the hash), or regenerate and stamp the concept and verify it again.
- Renaming or deleting a verified concept leaves its lock entry behind, and loading the bundle then fails with an
  error that names the concept and the `tokensaver okf unverify` command to run.

**Loader API** (`tokensaver.okf`):

- `load_bundle(root)` returns a `Bundle`, a mapping from concept id (the path without `.md`, such as
  `procedures/cancel-order`) to a frozen `Concept`: `type`, `description`, `tags`, `sources`, `generated`,
  `verified`, `status`, `superseded_by`, `stale_after`, `body`, `content_hash` and `locked_hash`. A file that
  cannot be parsed, or a broken `verified.lock`, raises `BundleError` naming the file.
- `is_usable(concept, now)` applies the rules above; `now` must be timezone-aware.
- `resolve(bundle, concept_id)` follows `superseded_by` from a deprecated concept to its replacement and returns
  `None` for a missing target, a cycle, or a deprecated concept with no replacement.
- `content_hash(body)` is the body hash used by the lock.

## Datasets

`make data` downloads and prepares the evaluation data, then splits it. The data card, `data/README.md`, is
written by the split step. It records the sources, the counts per split, the leakage check and the
SHA-256 fingerprints of every input. Everything under `data/raw/` and `data/processed/` is gitignored. Only the
card and the split manifest are committed. The synthetic queries of the live-data classifier have their own data
card, `data/synthetic/README.md` (see [Live-data bypass](#live-data-bypass)).

| Source | Hugging Face dataset | Licence | What is kept |
|---|---|---|---|
| Bitext customer support | `bitext/Bitext-customer-support-llm-chatbot-training-dataset` | cdla-sharing-1.0 | every row: query, intent, category and answer |
| Chatbot Arena | `lmarena-ai/arena-human-preference-55k` | apache-2.0 | English first-turn prompts up to 2,000 characters, plus the multi-turn chats (for compression tests) |
| GLUE QQP | `nyu-mll/glue` (`qqp`) | other | a seeded sample of 40,000 question pairs |

Each download is pinned to the commit recorded in its `REVISION` file. A rerun fetches the same commit.
QQP is used under Quora's dataset terms and is not redistributed; only row ids are committed.

**Steps.** `make data` runs `scripts/download_datasets.py` and then `scripts/prepare_datasets.py`, in separate
processes. The second script runs `prepare`, then `embed`, then `split`. The seed is `SEED ?= 42`. Each step must
peak under 2 GiB of memory, or its output is not recorded as complete. `embed` encodes every distinct text once
with `EMBEDDING_MODEL` (mps, batch size at most 32). It caches the vectors under `data/processed/embeddings/`,
so a rerun encodes only new texts.

**Splits.** Near-duplicates are queries with a cosine of 0.98 or more, joined into connected components. The
card shows the band samples this threshold was chosen from. Clusters are never split. The splits are 70/15/15
within each Bitext intent, and Arena is one stratum. A cluster larger than 15% of its stratum goes to train. The
files in `data/processed/` are:

- `queries_{train,validation,test}.parquet`: Bitext and Arena queries;
- `replay_test.parquet`: the final replay set, 2,000 Bitext and 1,000 Arena queries held out of every other split;
- `chats_{train,validation,test}.parquet`: multi-turn chats, each in its first turn's split;
- `qqp_{train,validation,test}.parquet`: QQP pairs, grouped so that no question cluster spans two splits.

`make final-eval` replays only the 1,000 replay queries marked `in_final_replay` (667 Bitext and 333 Arena).
Tune on validation data only. Test files and `replay_test.parquet` are read only by `make final-eval`, never by
PR or nightly evals. Bitext is templated, so its scores are optimistic, and Arena is the harder test. Results
are reported per source.

**The manifest decides.** `data/splits/manifest.parquet` lists every row's source, id, cluster, split and
`in_final_replay` flag. While it exists, `split` uses it instead of recomputing anything. It first checks that the
manifest and the prepared data match the fingerprints in the card. Any mismatch is an error and nothing is
overwritten. `uv run python scripts/prepare_datasets.py split --verify-rebuild` also recomputes the splits and
fails if they disagree with the manifest.

### Licences and attribution

Some committed files hold text from these sources, for example the two sheets of answer pairs,
`evals/datasets/router_judge_trial.csv` and `evals/datasets/router_human_labels.csv`.

- **Chatbot Arena 55k** (`arena-*` rows): prompts from `lmarena-ai/arena-human-preference-55k`, licensed
  [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0). They were written by users of the public Arena and may be
  wrong or offensive. Please cite: Wei-Lin Chiang, Lianmin Zheng, Ying Sheng, Anastasios Nikolas Angelopoulos, Tianle Li,
  Dacheng Li, Hao Zhang, Banghua Zhu, Michael Jordan, Joseph E. Gonzalez, Ion Stoica. *Chatbot Arena: An Open Platform
  for Evaluating LLMs by Human Preference.* 2024. [arXiv:2403.04132](https://arxiv.org/abs/2403.04132).
- **Bitext** (`bitext-*` rows): questions from `bitext/Bitext-customer-support-llm-chatbot-training-dataset` by Bitext,
  licensed [CDLA-Sharing-1.0](https://cdla.dev/sharing-1-0/). The Bitext data in this repository stays under that licence.
- **Built with Llama.** The answers in the two sheets were generated by `llama3.2:1b` and `llama3.2:3b`. Llama 3.2 is
  licensed under the [Llama 3.2 Community License](https://www.llama.com/llama3_2/license/), Copyright © Meta Platforms,
  Inc. All Rights Reserved. The answers are unedited model output: contact details, prices and other facts in them are
  made up.
- **Changes made here:** the prompts are a selection, with the gateway's instructions added, and each row shows two
  generated answers in random order.

## Router labels

The model router (next change, `add-model-router`) must learn which questions the small model answers as well as the
large one. These steps make the labels, for free (`add-router-labels`):

1. **Mac:** `make router-pool`. It needs Ollama running with both models pulled, but loads neither. It writes 2,000
   queries (1,400 train, 300 validation, 300 test; never the replay set) to `data/processed/router_pool.parquet`, with the
   exact messages the gateway would send without a signed-in customer, and both Ollama digests. Questions the gateway
   answers itself are left out.
2. **Google Drive:** make a folder `tokensaver-router` and upload `data/processed/router_pool.parquet` and
   `scripts/judge_and_label.py`.
3. **Colab:** open `notebooks/judge_and_label.ipynb`, choose a T4 GPU and run the cells in order. Ollama answers with the
   gateway's own model tags; a different digest stops the run. The first run is a trial of 120 rows, which holds the same
   mix of splits and sources as the whole pool. Every judge in `config/router_labelling.yaml` judges the same answers.
4. **After a disconnect:** run all cells again. Responses are saved to Drive every 200, and only missing ones are made.
5. **Choose a judge:** copy the trial's `results_<judge>.parquet` files into `data/raw/router/trial/` and run
   `make router-judge-trial-score`. Of the `candidates` in the config, it chooses the one that agrees most with 30 blind
   verdicts made by Claude ("agreement with a Claude reference", `evals/datasets/router_judge_trial.csv`). Those verdicts
   only choose; they do not show that the judge is good.
6. **Reviewer:** fill in `your_verdict` (A, B or TIE) for the 50 other pairs in `evals/datasets/router_human_labels.csv`.
   These verdicts are **model-assisted**, not blind human labels. ChatGPT, Gemini and DeepSeek gave first-pass verdicts: 28
   rows were unanimous and 22 disputed. The reviewer decided the disputed rows. A first spot-check changed 3 of 9 unanimous
   rows, so the reviewer reviewed the rest too, and changed two of those three back on a second look. The figure is called
   "agreement with the reviewer (model-assisted)".
7. **Final gate, once:** when the reviewer has confirmed the 50 verdicts, run `make router-judge-final-gate REVIEWED=yes`.
   The chosen judge must agree with at least 70% of them, agree more often than the best constant answer, and reach a
   Cohen's kappa of at least 0.4. If it fails, stop: no other judge is tried. If it passes, set `judge_prompt` in the config
   to it, run `make router-pool` again, upload the new pool and start the full run.
8. **Mac:** download the Drive folder `labels` (`router_results.parquet` and `parts/`) into `data/raw/router/`, then run
   `make router-import`. It checks everything before it writes anything, and refuses labels from a judge that has not
   passed the final gate. `make router-label-report` then writes `evals/reports/router_labels.md`.

| Judge | How it judges | Label | Stable when |
|---|---|---|---|
| `v1`, `v2` | names the better answer, in both orders | 0 only if large wins both | at most 25% of rows differ between the orders |
| `rubric` | grades one answer at a time: correct, answers the question, follows the instructions, safe; Bitext rows come with the dataset's answer | 1 if the small answer passes every check the large one passes | at least 90% of 30 rows get the same grades twice (a sanity check only) |
| `probabilities` | probabilities of A, B and tie, averaged over both orders | 0 only if large is preferred by more than 0.5 | no limit; the order effect is reported |

All four failed with Qwen2.5-7B-Instruct (2026-12-29), and all did worse than always answering "small is as good", which
agrees with 66.7% (20 of 30) of the Claude reference: `v1` 60.0%, `rubric` 60.0%, `probabilities` 53.3%, `v2` 46.7%.

The last attempt, `rubric-14b` and `probabilities-14b`, uses the same prompts and margin with
[Qwen2.5-14B-Instruct-AWQ](https://huggingface.co/Qwen/Qwen2.5-14B-Instruct-AWQ), Qwen's own 4-bit build (Apache-2.0). Its
rules were fixed on 2026-12-29, before any run. `probabilities-14b` was chosen and passed the final gate on 2026-12-30, exactly
at the limit: 70.0% (35 of 50) agreement with the reviewer (model-assisted), against 56.0% for the best constant answer, with
a Cohen's kappa of 0.42. It makes the labels; see [Known limitations](#known-limitations) for how far to trust them.

**Result of the full run** (train and validation rows; test labels stay sealed): label 1 for 62.3% (1,059 of 1,700), Bitext
59.0% and Arena 68.8%, classified live 60.6% and static 64.4%. No row was invalid. The details are in
`evals/reports/router_labels.md`.

Label 1 means that the small answer is as good as the large one. Colab saves
only the raw verdicts and the import derives the labels, so a changed rule needs no new Colab run. Test labels are sealed in
`data/processed/router_labels_test.parquet`: nothing here evaluates on them, and only the router report of
`add-model-router` reads them, once. The prompts and seeds are in `config/router_labelling.yaml`. Labels and responses are
not in git, so keep the Drive folder.

## Configuration

All settings come from `.env` (see `.env.example`).

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL`, `REDIS_URL` | (required) | PostgreSQL and Redis from `make up` |
| `PROVIDER` | `ollama` | `ollama`, or `claude` (a stub that refuses to start while `MAX_SPEND_USD=0`) |
| `OLLAMA_BASE_URL` | (required) | Ollama's OpenAI-compatible API, e.g. `http://localhost:11434/v1` |
| `OLLAMA_KEEP_ALIVE` | `30m` | how long Ollama keeps the model loaded after each call: whole seconds (`-1` = forever) or a duration such as `1h30m`; replaces any `keep_alive` a client sends |
| `LARGE_MODEL` | (required) | the model every request is sent to |
| `MAX_OUTPUT_TOKENS` | `256` | output token cap |
| `MAX_SPEND_USD` | `0` | paid providers refuse to run while this is 0 |
| `PRICE_PROFILE` | (required) | the price profile in `PRICES_FILE` used for projected cost at Claude list prices |
| `PRICES_FILE` | `config/prices.yaml` | the price table |
| `USAGE_WRITE_TIMEOUT_S` | `2` | limit for one request-log write; must be greater than 0 and at most 5 (2 to 5 recommended) |
| `PROMPT_CACHE_TTL` | `5m` | projected prompt-cache lifetime, `5m` or `1h`; also picks the cache-write price |
| `PROMPT_CACHE_SCOPE` | `workspace` | `workspace` (tenants share projected cache entries) or `tenant` |
| `PROMPT_CACHE_TIMEOUT_S` | `0.5` | limit for one prompt-cache Redis call before the request goes ahead uncached |
| `REQUEST_TIMEOUT_S` | `60` | whole-request deadline |
| `MODEL_LOADING_RETRY_DELAY_S` | `3` | wait before the single model-loading retry |
| `HEALTHZ_TIMEOUT_S` | `2` | per-check limit for `/healthz` |
| `EMBEDDING_MODEL` | (required by `make data`) | sentence-transformers model for query embeddings; without it the gateway treats every request as live |
| `EMBEDDING_DEVICE` | `mps` | embedding device for the data scripts; falls back to CPU with a warning when mps is missing |
| `GATEWAY_EMBEDDING_DEVICE` | `cpu` | device for the gateway's one shared embedding encoder; `cpu` is as fast as `mps` for one query and uses about 1 GB less memory |
| `EMBEDDING_BATCH_SIZE` | `32` | embedding batch size, 1 to 32 |
| `LIVE_DATA_MODEL` | `models/live_data/classifier.json` | the live-data classifier; missing or unreadable means every request is live |
| `LIVE_DATA_VOCABULARY` | `models/live_data/english_vocabulary.json` | the English vocabulary of the non-English rule; missing means every request is live |
| `LIVE_DATA_THRESHOLD` | (from the model file) | overrides the model file's threshold, 0 to 1 |
| `LIVE_DATA_TIMEOUT_S` | `0.5` | limit for one live-data decision; a slower one makes the request live |
| `CUSTOMER_SIGNING_ENABLED` | `false` | accept signed customer headers; when true, both secrets below are required |
| `CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY` | (empty) | URL-safe base64 of 32 bytes; encrypts the signing secrets. `.env` only |
| `CUSTOMER_ID_HASH_SALT` | (empty) | at least 32 characters; salts the `customer_hash` of the request log. `.env` only |
| `ACCOUNT_LOOKUP_TIMEOUT_S` | `0.5` | limit for one account lookup before the unavailable answer |
| `ACCOUNT_SERVICE_SEED`, `ACCOUNT_SERVICE_CUSTOMERS` | `7`, `50` | the seeded mock account service |
| `LIVE_ACCOUNT_RECORDS_FILE` | `config/live_account_records.yaml` | the keywords that choose record kinds; a bad file stops the gateway |

## Development

```bash
make test         # unit + integration tests (needs `make up`; the provider is mocked)
make test-ollama  # smoke test against the real local model
make lint         # ruff check, ruff format --check, mypy
make okf-validate # the knowledge bundle against OKF 0.3, with --strict
make data-bitext  # download the Bitext dataset at its pinned revision into data/raw/bitext/
make data         # all datasets: pinned downloads, prepare, embed, split (SEED ?= 42); see Datasets
make data-live-vocabulary / data-live-synthetic / train-live-data / eval-live-data
                  # the live-data classifier; see Live-data bypass
make router-pool / router-import / router-label-report
                  # the model router's labels; see Router labels
make eval-fast    # the PR eval suite: the mocked live-account dev eval (no Ollama, PostgreSQL or Redis)
make eval-live-account-test  # the read-once live-account test gate (needs Ollama); see Live account answers
make bench-prompt-cache  # 50 streaming requests through the running gateway (`make run`):
                         # projected prompt-cache saving and time to first token
```

The benchmark runs as its own tenant, so its rows never show up in a real tenant's usage. Create the tenant once
with `uv run tokensaver tenants create bench`, and pass its key as `TOKENSAVER_API_KEY`. A key of any other tenant
is refused before anything is sent (`BENCH_TENANT` changes the expected name). Set `TOKENSAVER_BASE_URL` if the
gateway is not at `http://localhost:8000/v1`; `--requests N` changes the count. Its system prompt and questions are synthetic
(`scripts/bench_prompt_cache_inputs/`). It prints the projected cost with and without prompt caching and the
saving, all as projected cost at Claude list prices, plus time to first token for the first request and the
median and p95 of the rest. Keeping the model loaded (`OLLAMA_KEEP_ALIVE`) is what keeps the repeats fast: on
the M2, a cold 3B model took 6.0 s to its first token and a warm one 0.12 s.

Every feature is an OpenSpec change in `openspec/changes/`. Each spec scenario has a test with the same name.

## Known limitations

**Router labels: a judge that only just passed** (`add-router-labels`). The model router will learn from labels made by
`probabilities-14b`:

- **It passed exactly at the bar:** 35 of 50 agreements with the reviewer (model-assisted), 70.0%, where 35 were needed. The
  best constant answer reaches 56.0% (28 of 50). Cohen's kappa is 0.42, where 0.4 was needed.
- **The true agreement is uncertain:** the Wilson 95% interval is 56.2% to 80.9%. Its lower end is about the constant answer's
  level.
- **It did badly on the Claude reference:** 16 of 30 (53.3%), below the constant answer "small is as good" (20 of 30, 66.7%).
  Those verdicts only chose between the two candidates.
- **The labels are noisy:** about 30% disagree with the reviewer.
- **The errors lean towards the small model:** the judge called the small answer as good in 31 of the 50 rows, the reviewer
  in 22. Of the 15 disagreements, 12 are label 1 where the reviewer preferred the large answer. A router trained on these
  labels may therefore send too much to the small model.
- **The answer order still matters:** the two orders name different winners in 49.2% of the train and validation rows (837 of
  1,700; 53.9% in the trial). Where they name opposite models, the judge picked the second answer 141 times and the first 18
  times. The label averages both orders.

Judge labels may therefore train and choose a router, but its quality must also be checked on human verdicts for a fresh sample of
routed answers. Judge and human figures are reported separately.

**Live account answers on a 3B model** (`add-live-account-context`). The read-once test gate failed and is recorded
as is (`evals/reports/live_account_test_result.json`), with no re-run and nothing tuned in response:

| Measure | Result | Gate |
|---|---|---|
| Cross-customer leaks (mocked and `llama3.2:3b`) | 0 | 0: pass |
| Facts correct on the test split, `llama3.2:3b` at temperature 0 | 47 of 50 (94%) | 48 of 50 (96%): fail |

The misses are named by id only (test-005, test-007, test-039). On dev, most misses were questions without an id
("Where's my order?"), where the model asked for an id or said it found nothing. A 50-case set cannot reliably
separate 94% from 96%: one answer is two points. Any instruction telling the model to say it cannot find something
made it refuse records it was given, so those decisions are made in code. With no customer, a live question gets a
model answer unless it names an identifier: the classifier's low precision below costs model calls, not wrong
sign-in prompts. Next (roadmap): answer simple fact questions from a code template with the model only for wording,
and try `qwen2.5:3b` for the live path in `add-model-router`, on a new test set.

**Live-data classifier: cost limits** (`add-live-data-bypass`, `make eval-live-data`). The classifier decides which
requests need one customer's own data, and so must never touch a response cache. Its recall gates pass. At its
threshold of 0.2111, chosen for 99% live recall on Bitext validation:

- live recall is 99.0% on Bitext validation (gate 99%) and 99.0% on synthetic validation (gate 97%);
- on the reviewer's test hard cases, live recall is 98.0% (floor 95%) and precision 59.8%;
- on the dev hard cases (reported, not gated), live recall is 98.1%.

It meets those gates by calling many static queries live. That costs cache hits, not safety:

| Measure (at the threshold) | Now | Target for `improve-live-data-classifier` |
|---|---|---|
| Bitext validation precision | 53.4% (1,057 of 2,488 static queries called live) | 80% or more |
| Arena validation prompts called live | 47.8% | below 25% |
| Test hard cases: precision | 59.8% (33 of 52 static called live) | reported |
| Recall gates | 99.0% Bitext, 99.0% synthetic, 98.0% test: pass | the same: 99% Bitext, 97% synthetic, 95% on the reviewed test set |

Arena prompts come from a general chatbot arena, not a shop's support chat, so few if any need one customer's data.

**How the setting was chosen.** Three selection rules were tried:

| Rule | Chose | Why it was replaced |
|---|---|---|
| Best mean average precision over both validation parts | C 10, synthetic weight 5 or 20 | It scores the whole ranking, but the gateway runs at one threshold: two settings with near-equal average precision had Bitext precision 79% and 61% at their own thresholds |
| Highest Bitext precision at the 99%-recall threshold | C 10, weight 1 | It put precision first, so it chose the setting that uses the synthetic data least: synthetic recall 79.6%, gate failed |
| Highest Bitext precision among settings that pass every recall gate (final) | C 0.1, weight 20 | Kept: recall is the requirement, precision the cost |

Only one setting passes the gates, and it has the lowest Bitext precision of the grid. The most precise setting
(Bitext precision 91.0%, Arena 27.8%) misses a fifth of the synthetic live queries.

**Why.** The classifier is a logistic regression on frozen bge-small embeddings. Those embeddings place a query by
its topic far more than by whose data it is about, so a linear model learns topic more than ownership.

**What it means now.** Nothing is cached yet, so none of this has an effect today. Once a response cache sits behind
the gate, about two in five static Bitext-like queries would bypass it at this precision. That is a cost issue, not
a safety issue: the recall gates, which v1 passes, are what keep live requests out of the cache.

**Next.** The planned change `improve-live-data-classifier` fine-tunes bge-small or MiniLM with a classification head
in Colab. Its targets are the table above: the same recall gates, Bitext validation precision of 80% or more, and an
Arena live share below 25%. It chooses its setting by the same rule. It is not a prerequisite of the semantic cache
(`add-semantic-cache`), because v1 already passes every recall gate. It must land before `add-eval-suite` and
`make final-eval`, and it is measured by the response-cache hit rate and the projected cost at Claude list prices,
before and after. Details: `openspec/changes/archive/2026-12-26-add-live-data-bypass/design.md`,
"Known limitations".

## Design decision
What went wrong - Streaming responses lost cost data when client disconnects. Recording usage in the stream's cleanup wasn't enough, because Starlette cancelled that cleanup too. I shielded the write with a timeout, forced deterministic generator cleanup, made recording idempotent, and covered both disconnect paths with tests.
When a user closes the connection mid-stream, the web server (Uvicorn) and the framework (Starlette) clean up, and how they do it depends on a version setting (ASGI 2.3 vs 2.4)
