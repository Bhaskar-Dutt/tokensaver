# Proposal: add-live-data-bypass

## Why

The semantic cache (`add-semantic-cache`) will reuse one answer for similar questions. That is safe for policy and
how-to questions. It is wrong for questions about one customer's own order, refund, invoice, payment or account:
a cached "your order shipped yesterday" would answer a different customer. Before any answer cache exists, the
gateway needs a way to decide which requests must never touch one. When it cannot decide, it must fall on the
safe side.

## What Changes

- **Intent labels.** Each of Bitext's 27 intents is labelled `live` or `static` in a committed config file.
  `live` means the answer needs a specific customer's order, payment, refund, invoice or account state. `static`
  means a policy or how-to answer. The proposed mapping (design decision 1 gives the reasons):
  - live (9): `cancel_order`, `change_order`, `track_order`, `delivery_period`, `get_refund`, `track_refund`,
    `check_invoice`, `get_invoice`, `payment_issue`;
  - static (18): `place_order`, `change_shipping_address`, `set_up_shipping_address`, `delivery_options`,
    `check_cancellation_fee`, `check_payment_methods`, `check_refund_policy`, `create_account`, `delete_account`,
    `edit_account`, `switch_account`, `recover_password`, `registration_problems`, `complaint`, `review`,
    `contact_customer_service`, `contact_human_agent`, `newsletter_subscription`.
- **Rules first.** Before the classifier, two rules force a request live:
  - it holds an identifier (an order, account, invoice or tracking number, an email address, or an id such as
    C-0042 or #123);
  - langdetect, with a fixed seed, finds it is not English, and fewer than half of its words are in an English
    vocabulary built from train queries only: Bitext's, plus words that recur in English Arena prompts
    (`models/live_data/english_vocabulary.json`, committed).

  A fired rule skips the classifier, and the decision records which rule fired.
- **Classifier.** Logistic regression on bge-small embeddings of Bitext queries and synthetic query-level queries:
  - trained on `queries_train` and tuned on `queries_validation`, the committed splits of
    `add-datasets-and-splits`, plus the `train` and `validation` rows of the synthetic data, and nothing else;
  - the threshold is the highest one with live recall of 99% or more on each validation part, Bitext and synthetic;
  - saved as JSON (weights, bias, threshold, embedding model, metrics and fingerprints of its training data) in
    `models/live_data/classifier.json`, and committed.
- **Synthetic query-level data.** Intent-level labels taught the model topics, not "about my data": the first
  hard-case run found 79% live recall, with personal account questions scored near 0. So `LARGE_MODEL`, run
  locally, generates about 1,200 short support messages from a committed list of 20 categories:
  - live: questions about the asker's own account, balances, charges, requests or orders;
  - static: general questions on the same topics; static messages that sound personal ("my order", "I paid") are
    dropped.

  They are split into train and validation by near-duplicate cluster, and described in a data card. The reviewer
  spot-checks a sample before training.
- **Hard cases.** Two sets of about 100 queries, with near-identical pairs such as "what is your refund policy"
  (static) and "where is my refund" (live), and phrasings unlike Bitext's templates:
  - `evals/datasets/live_data_hard_cases_dev.jsonl`, the first set, whose misses shaped the rules and the synthetic
    data. It is reported only.
  - `evals/datasets/live_data_hard_cases_test.jsonl`, written by the reviewer in a fresh session that has never
    seen the dev set. It is report-only until the reviewer records a review. From then on the eval also fails if
    the decision's live recall on it is below 95%, and an edit after the review fails the eval until the cases
    are reviewed again.

  An eval reports live recall and precision on Bitext validation and on each hard-case set. The hard cases are
  never used for training or tuning.
- **Gateway decision.**
  - Every chat completion is classified before the provider call, from its user messages.
  - A request classified live is never read from or written to a response cache. This change adds the response-cache
    hook that later caches must go through. The only implementation for now stores nothing.
  - The projected Claude prompt cache keeps working for live requests, because its prefix holds no customer
    data.
  - The threshold is read from config: `LIVE_DATA_THRESHOLD`, or else the model file's own threshold.
- **Fail safe.** A missing, unreadable or mismatched model file, a missing `EMBEDDING_MODEL`, a classifier error or a
  timeout makes the request live.
- **Logging.** Each request-log row records the decision (`live_data`), the score (`live_score`, empty unless the
  classifier decided) and the reason (`live_reason`: `classified`, the rule that fired, or the fail-safe cause). It
  never records message text or a matched identifier.
- **Customer data stays after the prefix.** Customer-specific data must never be part of the cacheable prompt prefix.
  The prompt layout gains a customer-data slot placed after it, and a test checks that a request's prefix hash is the
  same with and without customer data.
- **Mock account service.** An in-process service of seeded fake customers, orders, refunds and invoices, with
  example.com emails and no real customer data. It returns identical records for the same seed. It is used by
  tests and by a demo script. The gateway does not call it yet.

## Capabilities

### New Capabilities
- `live-data-bypass`: the intent labels, the synthetic query-level data, the classifier and its training and
  threshold, the rules before it, the dev and test hard-case eval, the per-request live/static decision with its
  fail-safe rule, the response-cache gate and the logged decision.
- `mock-account-service`: the seeded fake account data that answers live queries in tests and demos.

### Modified Capabilities
- `prompt-caching`: "Stable prefix layout" now names customer-specific data among what must come after the
  stable prefix, with a scenario checking the prefix hash is unchanged by it.

## Impact

- **Depends on:**
  - `add-datasets-and-splits` (archived): the committed manifest, the split files and the embedding cache;
  - `add-prompt-caching` (archived): the prompt layout and prefix hash;
  - `add-cost-accounting` (archived): the request log, which already has route `cache`.
- **Used by:**
  - `add-semantic-cache`, which plugs into the response-cache hook and must honour its gate;
  - `add-live-account-context`, which uses the customer-data slot and the mock service (see Out of scope).
- **New code:**
  - `src/tokensaver/classifier/` (the rules, the classifier and the request decision);
  - `src/tokensaver/cache/` (the response-cache protocol, gate and null cache);
  - `src/tokensaver/accounts/` (the mock account service);
  - `scripts/generate_live_data_synthetic.py`, `scripts/train_live_data.py`, `scripts/eval_live_data.py` and
    `scripts/demo_accounts.py`;
  - migrations `0005` and `0006`.
- **New files:**
  - `config/live_data_intents.yaml` and `config/live_data_synthetic_categories.yaml`;
  - `data/synthetic/live_data_queries.parquet`, its data card `data/synthetic/README.md`, and
    `data/synthetic/spot_check.md` (all committed);
  - `models/live_data/classifier.json` (committed);
  - `evals/datasets/live_data_hard_cases_dev.jsonl`;
  - `evals/datasets/live_data_hard_cases_test.jsonl` and its `.review.json`, both written only by the reviewer;
  - `evals/reports/live_data.md`.
- **New env vars:**
  - `LIVE_DATA_MODEL` (default `models/live_data/classifier.json`);
  - `LIVE_DATA_THRESHOLD` (optional; overrides the model's threshold);
  - `LIVE_DATA_TIMEOUT_S` (default 0.5).

  - `GATEWAY_EMBEDDING_DEVICE` (default `cpu`).

  The gateway also reads the existing `EMBEDDING_MODEL`; the data scripts keep `EMBEDDING_DEVICE` (default `mps`).
- **Dependencies:**
  - `sentence-transformers` moves from the dev group to the main dependencies, because the gateway now embeds
    queries at runtime (measured: about 475 MB for the whole gateway, with the encoder on the CPU);
  - `langdetect` becomes a main dependency, for the non-English rule;
  - `scikit-learn` is added to the dev group for training.

  The gateway itself scores with numpy, so it never imports scikit-learn.
- **Database:** three nullable columns on `request_log`: `live_data` (boolean), `live_score` (double precision) and
  `live_reason` (text).
- **Make targets:** `make data-live-synthetic`, `make train-live-data` and `make eval-live-data`.
- **Shared encoder:** the gateway holds one embedding encoder, created in the app lifespan. The semantic cache
  and RAG must reuse it rather than load their own.
- **Machine:**
  - classification adds the rules (about 1.5 ms) and one bge-small embedding per request (measured: p50 9.5 ms, p95
    20 ms on the CPU);
  - the synthetic generation calls the local `LARGE_MODEL` about 100 times, cached.

  No money is spent.

## Out of scope

- The semantic cache itself, and serving cache hits for streaming requests (`add-semantic-cache`).
- Putting a customer's records into prompts. That is the planned follow-up change `add-live-account-context`: for
  a live request, it fetches the customer's records from the mock account service and adds them to the prompt
  after the cacheable prefix, through this change's customer-data slot. Its open question is how the customer id
  is trusted: it must come from a header set by the tenant's backend, never by the end user.
- Answering live queries from the mock service in the gateway, or any real account system.
- Routing between the small and large model (`add-model-router`).
- Refusing requests for someone else's data (another person's orders or account). That is for `add-guardrails`;
  this change only makes them live, so they are never cached.
- Using `queries_test` or the replay set; they stay for `make final-eval`.
