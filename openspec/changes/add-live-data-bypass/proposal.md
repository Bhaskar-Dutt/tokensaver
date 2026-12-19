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
- **Classifier.** Logistic regression on bge-small embeddings of Bitext queries:
  - trained on `queries_train` and tuned on `queries_validation`, the committed splits of
    `add-datasets-and-splits`, and nothing else;
  - the threshold is the highest one with live recall of 99% or more on validation;
  - saved as JSON (weights, bias, threshold, embedding model, metrics and fingerprints of its training data) in
    `models/live_data/classifier.json`, and committed.
- **Hard cases.** About 100 queries in `evals/datasets/live_data_hard_cases.jsonl`, checked by hand by the
  reviewer. They include near-identical pairs such as "what is your refund policy" (static) and "where is my
  refund" (live), and phrasings unlike Bitext's templates. An eval reports live recall and precision on Bitext
  validation and on the hard cases. The hard cases are never used for training or tuning. They are report-only
  until the reviewer records a review of them. From then on the eval also fails if hard-case live recall is below
  95%, and an edit after the review fails it until the cases are reviewed again.
- **Gateway decision.**
  - Every chat completion is classified before the provider call, from its user messages.
  - A request classified live is never read from or written to a response cache. This change adds the response-cache
    hook that later caches must go through. The only implementation for now stores nothing.
  - The projected Claude prompt cache keeps working for live requests, because its prefix holds no customer
    data.
  - The threshold is read from config: `LIVE_DATA_THRESHOLD`, or else the model file's own threshold.
- **Fail safe.** A missing, unreadable or mismatched model file, a missing `EMBEDDING_MODEL`, a classifier error or a
  timeout makes the request live.
- **Logging.** Each request-log row records the decision (`live_data`) and the score (`live_score`, empty when the
  decision came from the fail-safe rule).
- **Customer data stays after the prefix.** Customer-specific data must never be part of the cacheable prompt prefix.
  The prompt layout gains a customer-data slot placed after it, and a test checks that a request's prefix hash is the
  same with and without customer data.
- **Mock account service.** An in-process service of seeded fake customers, orders, refunds and invoices, with
  example.com emails and no real customer data. It returns identical records for the same seed. It is used by
  tests and by a demo script. The gateway does not call it yet.

## Capabilities

### New Capabilities
- `live-data-bypass`: the intent labels, the classifier and its training and threshold, the hard-case eval, the
  per-request live/static decision with its fail-safe rule, the response-cache gate and the logged decision.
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
  - `src/tokensaver/classifier/` (the classifier and the request decision);
  - `src/tokensaver/cache/` (the response-cache protocol, gate and null cache);
  - `src/tokensaver/accounts/` (the mock account service);
  - `scripts/train_live_data.py`, `scripts/eval_live_data.py` and `scripts/demo_accounts.py`;
  - migration `0005`.
- **New files:**
  - `config/live_data_intents.yaml`;
  - `models/live_data/classifier.json` (committed);
  - `evals/datasets/live_data_hard_cases.jsonl`;
  - `evals/reports/live_data.md`;
  - `evals/datasets/live_data_hard_cases.review.json`, written only by the reviewer.
- **New env vars:**
  - `LIVE_DATA_MODEL` (default `models/live_data/classifier.json`);
  - `LIVE_DATA_THRESHOLD` (optional; overrides the model's threshold);
  - `LIVE_DATA_TIMEOUT_S` (default 0.5).

  The gateway also reads the existing `EMBEDDING_MODEL` and `EMBEDDING_DEVICE`.
- **Dependencies:**
  - `sentence-transformers` moves from the dev group to the main dependencies, because the gateway now embeds
    queries at runtime (torch adds about 0.6 GB to the gateway's memory);
  - `scikit-learn` is added to the dev group for training.

  The gateway itself scores with numpy, so it never imports scikit-learn.
- **Database:** two nullable columns on `request_log`: `live_data` (boolean) and `live_score` (double precision).
- **Make targets:** `make train-live-data` and `make eval-live-data`.
- **Shared encoder:** the gateway holds one embedding encoder, created in the app lifespan. The semantic cache
  and RAG must reuse it rather than load their own.
- **Machine:** classification adds one bge-small embedding per request, estimated at 10–30 ms on mps. No LLM is
  called and no money is spent.

## Out of scope

- The semantic cache itself, and serving cache hits for streaming requests (`add-semantic-cache`).
- Putting a customer's records into prompts. That is the planned follow-up change `add-live-account-context`: for
  a live request, it fetches the customer's records from the mock account service and adds them to the prompt
  after the cacheable prefix, through this change's customer-data slot. Its open question is how the customer id
  is trusted: it must come from a header set by the tenant's backend, never by the end user.
- Answering live queries from the mock service in the gateway, or any real account system.
- Routing between the small and large model (`add-model-router`).
- Using `queries_test` or the replay set; they stay for `make final-eval`.
