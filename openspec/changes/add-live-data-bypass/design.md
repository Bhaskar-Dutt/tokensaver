# Design: add-live-data-bypass

## Context

See proposal.md (Why). The current state that shapes the approach:

- **Gateway** (`gateway/proxy.py`). Each chat completion goes through these steps:
  1. it is authenticated;
  2. `build_layout` splits it into a stable prefix and a variable part;
  3. the projected Claude prompt cache decides whether the prefix is read or written;
  4. the request goes to `LARGE_MODEL`;
  5. one `request_log` row is written.

  There is no response cache yet. `src/tokensaver/cache/` and `src/tokensaver/classifier/` are empty packages.
- **Request log.** `Route` already includes `cache`, and cost accounting already prices a cache hit at 0.
- **Prompt layout.** `build_layout(request, context_block)` puts the context block inside the prefix, after the
  leading system and developer messages. Nothing places per-customer data yet.
- **Data** (`add-datasets-and-splits`):
  - `data/processed/queries_{train,validation}.parquet` hold `query_id, text, intent, stratum, source, cluster_id`;
    Arena rows have no intent;
  - the embedding cache `data/processed/embeddings/BAAI__bge-small-en-v1.5/` already holds a vector for every
    query text;
  - the committed `data/splits/manifest.parquet` decides the splits;
  - Bitext train has 17,455 queries and validation 3,713.
- **Dependencies.** `sentence-transformers` is a dev dependency today, and the gateway never imports torch.
  scikit-learn 1.10.0 is installed as one of its transitive dependencies.
- **Evals.** `tokensaver.evals.run`, which `make eval-fast` calls, does not exist yet. `evals/datasets/` and
  `evals/reports/` are empty.
- **Machine.** 8 GB M2. Ollama holds one model (the 3B model takes about 2.5 GB).

## Goals / Non-Goals

**Goals:**
- One decision per request, made before any cache or provider call, that every later cache must go through.
- Erring towards live: a wrong "live" only loses a cache hit, while a wrong "static" could show one customer
  another customer's answer.
- The runtime scores with the same embedding stack the training vectors came from.
- No test needs a model, a GPU or the network.

**Non-Goals:**
- A real response cache, cache keys, or serving cached answers to streaming requests.
- Choosing the classifier by hard-case results. The hard cases are reported, never tuned on.
- Reaching for the account service from the gateway.

## Decisions

### 1. Intent labels

`config/live_data_intents.yaml` lists every intent under `live` or `static`, with a one-line `reason` for the
ambiguous ones. The rule is the user's: an intent is live if answering needs a specific customer's order, payment,
refund, invoice or account state. Ambiguous intents were decided from random Bitext samples of each.

| Intent | Label | Reason (ambiguous ones) |
|---|---|---|
| `cancel_order` | live | |
| `change_order` | live | |
| `track_order` | live | |
| `track_refund` | live | |
| `delivery_period` | live | Most queries ask when *their* parcel arrives ("how soon can I expect my parcel?"); that needs the order's shipping state. |
| `get_refund` | live | Queries point at one payment ("I paid {{Refund Amount}} for this order"); eligibility depends on that order. |
| `check_invoice` | live | Queries name one invoice or purchase ("bill #00108", "invoices from last purchase"). |
| `get_invoice` | live | Phrased as how-to, but asks for one invoice ("invoice #85632"), whose existence the answer depends on. |
| `payment_issue` | live | Reports a failed payment; resolving it needs that payment's state. |
| `place_order` | static | |
| `change_shipping_address` | static | Asks how to update the address; the steps are the same for everyone. Changing an order in transit is `change_order`. |
| `set_up_shipping_address` | static | |
| `delivery_options` | static | |
| `check_cancellation_fee` | static | Asks for the fee schedule ("early termination fees"), a policy, not one order's fee. |
| `check_payment_methods` | static | |
| `check_refund_policy` | static | |
| `create_account` | static | |
| `delete_account` | static | The action happens in the account system; the answer is the same steps for everyone. |
| `edit_account` | static | As `delete_account`. |
| `switch_account` | static | As `delete_account`. |
| `recover_password` | static | Generic reset steps; the answer holds no account state. |
| `registration_problems` | static | How to report a sign-up problem; generic. |
| `complaint` | static | How to file a complaint; a procedure, not one order's state. |
| `review` | static | |
| `contact_customer_service` | static | |
| `contact_human_agent` | static | |
| `newsletter_subscription` | static | |

There are 9 live and 18 static intents, so about a third of Bitext queries are live. The loader checks that the
file names exactly the 27 intents found in the prepared Bitext data, each once.

*Alternative:* labelling queries one by one. It lost because the 27 intents are the unit Bitext gives, and about
26,000 hand labels are not feasible. Query-level surprises are what the hard cases measure.

### 2. Training: cached vectors, Bitext train only

`scripts/train_live_data.py` (`make train-live-data`):
1. Read `queries_train.parquet` and `queries_validation.parquet`, and keep `source == "bitext"`. Nothing else is
   opened: the paths come from these two names, and a test makes the test, replay and hard-case files unreadable.
2. Check every row against the committed manifest. Its `(source, row_id)` must exist there with the same split.
3. Label each row from the intent file.
4. Read the vectors from the embedding cache. No model is loaded; a missing vector is an error telling the user to
   run `make data`.
5. Fit `sklearn.linear_model.LogisticRegression` (lbfgs, `class_weight="balanced"`, `max_iter=2000`) for C in
   {0.1, 1, 10}, and keep the C with the best average precision on validation. Validation is the tuning set, so
   choosing C there is allowed; the hard cases play no part.

Arena queries are left out of training. They have no intent label, and most are not support queries.
Labelling them all `static` would teach the model that unfamiliar phrasing means static, which is the unsafe
direction. The eval reports the share of Arena validation prompts the model calls live, as information.

*Alternatives:*
- k-nearest neighbours over the cached vectors lost: the runtime would need all 17,000 training vectors, and it
  is harder to set a recall threshold for.
- A small MLP lost: more to tune, with no shown need. Logistic regression on bge embeddings is the usual strong
  baseline, and a hard-case miss would show if it is not enough.

**Dependency.** scikit-learn goes in the dev group, for training only. The alternative, a hand-written logistic
regression in numpy, lost: more code to trust for the same result, and scikit-learn is already installed.

### 3. Threshold for 99% live recall

The candidates are the scores of the live validation queries. The chosen threshold is the highest candidate `t`
at which `recall(t) = |live with score >= t| / |live| >= 0.99`. Precision at `t` counts static queries scoring at
or above `t`.

Training fails if there is no live validation query. With at least one, the lowest live score always reaches 100%
recall. The threshold, the validation recall and precision there, and the Arena live share are written to the
model file.

### 4. Model file: JSON, no pickle

`models/live_data/classifier.json` (committed, about 10 KB) holds:
- `format: 1`, `embedding_model`, `dim`, `weights` (384 floats), `bias`, `threshold`, `C`;
- `metrics` (validation recall, precision and counts at the threshold);
- `trained_on`: the manifest's SHA-256, the intent file's SHA-256, and the train and validation row counts.

It holds no timestamp, so retraining on the same data gives the same file.

*Alternative:* scikit-learn's pickle or joblib. It lost because unpickling runs code from a file, and pickles are
tied to the scikit-learn version. The gateway scores with numpy, `sigmoid(X @ w + b)`, and never imports
scikit-learn.

### 5. Runtime classifier and its failure modes

**One shared encoder.** The app lifespan creates one embedding encoder per gateway process, the existing
`tokensaver.data.embed.SentenceTransformerEncoder` for `EMBEDDING_MODEL`. It uses `EMBEDDING_DEVICE`, falls back to
the CPU with a warning, and normalises its output. The lifespan warms it up with one encode and keeps it as
`Services.encoder`, together with the lock that serialises its use. Every user of embeddings in the gateway takes
this instance: the live-data classifier now, and the semantic cache and RAG later. They never load their own copy,
so the model's memory is paid once. When `EMBEDDING_MODEL` is unset or the model fails to load, `Services.encoder`
is `None`. `create_app` gains an `encoder` parameter, so tests pass a fake. CLAUDE.md records this rule under
Machine limits.

**Startup.** `tokensaver.classifier.live_data.LiveDataClassifier` is built in the app lifespan from the shared
encoder:
1. It reads the model file and checks `format`, `dim`, and that `embedding_model` equals `EMBEDDING_MODEL`.
2. It takes `Services.encoder`. If that is `None`, the cause is `no_embedding_model`, or the load error.

If any startup step fails, the lifespan installs a `FailSafeClassifier` instead and logs one warning naming the
cause. The gateway still starts. `create_app` gains a `live_data` parameter, so tests pass fakes.

**Per request**, `decide(request)`:
1. Collect the text of every user message (text parts only).
2. Encode them in one batch in a worker thread (`anyio.to_thread.run_sync`), under the shared encoder's lock.
3. Score them and take the maximum.

The whole call runs under `asyncio.timeout(LIVE_DATA_TIMEOUT_S)`.

The result is `LiveDecision(live: bool, score: float | None, reason)`, where `reason` is `classified` or a
fail-safe cause. These give a live decision with no score:
- `model_missing`, `model_invalid`, `embedding_mismatch` and `no_embedding_model` (from startup);
- `no_user_text`;
- `error` (an exception while scoring);
- `timeout`.

Startup causes are warned about once, at startup. Per-request causes get a warning each.
`live_data_fail_safe_total` counts fail-safe decisions, for `add-observability`.

Every user message is scored, not only the last. "And where is it now?" after "where is my order #123" is live
because of the earlier turn.

**Threshold.** `LIVE_DATA_THRESHOLD`, when set, replaces the model's threshold. It is validated to be in [0, 1].
Both values are logged once at startup.

### 6. The response-cache gate

`tokensaver.cache` defines:
- `ResponseCache`, a protocol: `lookup(request) -> ChatCompletion | None` and `store(request, completion)`;
- `NullResponseCache`, which never hits and stores nothing;
- `CacheGate(inner)`, the only object the gateway holds.

`CacheGate.lookup(request, decision)` and `CacheGate.store(request, completion, decision)` do nothing for a live
decision and never call `inner`. So a cache added later cannot be reached by a live request even if the proxy code
changes. Errors from `inner` are logged and treated as a miss; they never fail the request.

The proxy flow becomes:
1. authenticate;
2. `decide`;
3. for a static, non-streaming request, `lookup`. On a hit, answer with route `cache` and the stored usage, with no
   prompt-cache projection and no provider call;
4. on a miss, take the existing path (prompt-cache projection, provider);
5. after a successful non-streaming answer to a static request, `store`.

Streaming requests skip steps 3 and 5. The decision goes into the `UsageRecord` in every case.

*Alternative:* a boolean on `request.state` that each future cache must remember to check. It lost because the
gate makes forgetting impossible.

### 7. Customer data after the prefix

`build_layout(request, context_block=None, customer_block=None)` inserts `customer_block` as a system message just
before the last user message. If there is no user message, it is appended at the end. The prefix length is fixed
before this insertion, so the block can never join the prefix.

`tokensaver.accounts.render_customer_block(records)` turns a customer's records into that text in a fixed order,
so the same records give the same block. The scenario test builds a prompt with and without the block and compares
prefix hashes. This change gives `customer_block` no gateway caller. The planned follow-up `add-live-account-context` uses it
to add a live request's records from the mock account service. How that change trusts the customer id (a header
set by the tenant's backend, never by the end user) is its own open question.

*Alternative:* putting customer data right after the prefix, at the start of the variable part. It lost because
the conversation history would then follow the customer data, and a later conversation-prefix cache could include
it.

### 8. Mock account service

`tokensaver.accounts` holds:
- dataclasses `Customer` (`C-0001`), `Order` (`O-000001`), `Refund` (`R-000001`) and `Invoice` (`INV-000001`);
- an `AccountService` protocol, so a real service can replace the mock later;
- `MockAccountService(seed, customers=50)`.

Each customer gets 1–5 orders with these fields:
- a status from `processing`, `shipped`, `delivered`, `cancelled`;
- a placement date counted in days from a fixed date, 2026-01-01, never from the clock;
- items and a total in cents.

Refunds and invoices are drawn only for that customer's own orders.

**Determinism.** Python guarantees that `random.Random(seed).random()` gives the same stream across versions,
but not `choice` or `randint`. So the generator uses only `random()`, with its own small helpers to pick and to
draw integers.

**No real data.** Names come from a fixed in-code list of made-up first and last names. Emails are
`first.last.NNNN@example.com`, a domain reserved by RFC 2606.

Lookups return `None` for unknown ids. `scripts/demo_accounts.py --seed 7 --customer C-0001` prints one customer's
records and the rendered customer block.

*Alternative:* a separate HTTP mock service (FastAPI on its own port). It lost because nothing calls it over HTTP
yet. An in-process service behind a protocol is enough for tests and demos, and adds no process to the 8 GB machine.

### 9. Logging the decision

Migration `0005` adds two nullable columns to `request_log`: `live_data boolean` and `live_score double
precision`. Old rows keep both empty. `UsageRecord`, `UsageRow` and the insert gain the two fields. They hold no
text. Every recorded request of this change has a decision, including failed ones, because `decide` runs first.

### 10. Hard cases and the eval

`evals/datasets/live_data_hard_cases.jsonl` has one object per line: `id`, `text`, `label` (`live` or `static`),
`pair` (shared by the two halves of a pair, else null) and `note`. The planned contents are about 100 queries:
- 40 near-identical pairs, such as "what is your refund policy" / "where is my refund", "how long does delivery
  take" / "when will my order arrive", "how do I get an invoice" / "send me invoice 4471";
- 20 single queries phrased unlike Bitext: slang, typos, bare order numbers, several questions in one message, and
  questions about other people's orders.

The implementer drafts the file. The reviewer then checks every label by hand, fixes what is wrong, and records
the review (task 5.2, which only the reviewer ticks).

**The review record.** The eval cannot read a checkbox in tasks.md, which moves when the change is archived. So the
review is a file: `evals/datasets/live_data_hard_cases.review.json`, holding the hard-case file's SHA-256, the
reviewer's name and the date. Only the reviewer writes it, by running
`uv run python scripts/eval_live_data.py review --by <name>` in their own terminal. The command shows the number of
cases and the hash, and asks for confirmation. It refuses when its input is not a terminal, so an agent cannot run
it. The implementer never runs this command and never writes the file. This mirrors `okf verify` and
`knowledge/verified.lock`.

`scripts/eval_live_data.py` (`make eval-live-data`):
- scores the Bitext validation queries from the embedding cache;
- scores the hard cases with the encoder, caching their vectors in the same embedding cache;
- writes `evals/reports/live_data.md` (committed), with live recall, precision and counts for each set, the
  threshold used, and every misclassified hard case.

It reads no test or replay data.

**When the eval passes.**
- Validation live recall is 99% or more at the threshold used, and the report is written.
- With no review record, the hard-case numbers are only reported, and the report says the hard cases are not yet
  reviewed.
- With a review record that matches the file, hard-case live recall must also be 95% or more. A miss fails the eval
  with the recall and the floor. The reviewer can then lower `LIVE_DATA_THRESHOLD`, or retrain, and run it again.
- With a review record that does not match the file (the cases were edited after the review), the eval fails until
  the reviewer reviews again. An edit cannot quietly remove the floor.

### 11. Settings

`Settings` gains:
- `embedding_model: str | None = None`;
- `embedding_device: str = "mps"`;
- `live_data_model: Path = Path("models/live_data/classifier.json")`;
- `live_data_threshold: float | None` (in [0, 1]);
- `live_data_timeout_s: float = 0.5` (greater than 0).

`EMBEDDING_MODEL` stays optional for the gateway: when it is missing, every request is live (`no_embedding_model`).
That is the safe side, and it keeps existing test settings valid. `.env.example` gains the three `LIVE_DATA_*`
lines.

### 12. Memory and latency on the 8 GB Mac

- **Gateway.** Importing torch and loading bge-small (33M parameters, about 130 MB) raises the gateway process to
  about 0.6–0.8 GB resident. Startup takes about 3–5 s longer for the import and the warm-up encode.
- **Per request.** One batched encode of a few short texts: an estimated 10–30 ms on warm mps, and more on the CPU
  fallback. Task 4.4 measures it.
- **Training.** It loads no model. It reads about 21,000 cached vectors (about 32 MB) and fits in seconds.
- **Eval.** It loads bge-small for about 100 texts.
- **Ollama.** bge-small is an embedding model, not an LLM, and nothing here loads an Ollama model. The one Ollama
  model (about 2.5 GB) plus the gateway (about 0.8 GB), Postgres and Redis fit in 8 GB.

**Dependency move.** `sentence-transformers` moves to the main dependencies. The alternative was fastembed
(ONNX Runtime, no torch, about 200 MB smaller). It lost because it runs on the CPU only, and because the training
vectors came from sentence-transformers. A different runtime would shift the scores around a threshold tuned to
99% recall.

### 13. Tests

All of these use fakes: a fake encoder that returns planted vectors, a JSON model file written by the test, a
recording response cache, and the existing fake provider. None needs a model.

| Scenario | Test |
|---|---|
| An unlabelled intent stops training | `test_an_unlabelled_intent_stops_training` |
| Classifier trained only on train/validation | `test_classifier_trained_only_on_train_validation` |
| The threshold keeps 99% live recall on validation | `test_the_threshold_keeps_99_live_recall_on_validation` |
| The evaluation reports both sets | `test_the_evaluation_reports_both_sets` |
| A question about one customer's refund is live | `test_a_question_about_one_customer_s_refund_is_live` |
| Any live user message makes the conversation live | `test_any_live_user_message_makes_the_conversation_live` |
| Threshold read from config | `test_threshold_read_from_config` |
| A threshold outside 0 to 1 is refused | `test_a_threshold_outside_0_to_1_is_refused` |
| Live query bypasses cache | `test_live_query_bypasses_cache` |
| A static query uses the response cache | `test_a_static_query_uses_the_response_cache` |
| Missing model fails safe | `test_missing_model_fails_safe` |
| A model trained on another embedding model fails safe | `test_a_model_trained_on_another_embedding_model_fails_safe` |
| A slow classifier fails safe | `test_a_slow_classifier_fails_safe` |
| Decision and score are logged | `test_decision_and_score_are_logged` (needs `make up`, like the other request-log tests) |
| Mock service returns seeded data deterministically | `test_mock_service_returns_seeded_data_deterministically` |
| Seeded data holds no real customer data | `test_seeded_data_holds_no_real_customer_data` |
| Records belong to their customer | `test_records_belong_to_their_customer` |
| An unknown id is not found | `test_an_unknown_id_is_not_found` |
| Customer data does not change the prefix hash | `test_customer_data_does_not_change_the_prefix_hash` |
| Hard cases are report-only until reviewed | `test_hard_cases_are_report_only_until_reviewed` |
| Reviewed hard cases need 95% live recall | `test_reviewed_hard_cases_need_95_live_recall` |
| Hard cases changed after their review fail the evaluation | `test_hard_cases_changed_after_their_review_fail_the_evaluation` |
| A review is recorded only from a terminal | `test_a_review_is_recorded_only_from_a_terminal` |

The existing prompt-caching layout tests stay as they are.

**The eval for this change** is `make eval-live-data` on the real model, under the criteria of decision 10.

## Risks / Trade-offs

- **[Trade-off] Labels come from intents, not from each query.** Policy-style queries inside a live intent ("what
  is the delivery period") are labelled live. → This errs towards live, so it costs cache hits, not wrong answers.
  The hard-case pairs show how often it happens.
- **[Risk] Bitext validation recall is optimistic.** Its templates are close to training. → The hard cases measure
  phrasing outside the templates. `LIVE_DATA_THRESHOLD` can be lowered without retraining if the report shows
  misses.
- **[Risk] A timed-out encode keeps running in its thread** and holds the lock, so requests right after it also
  time out. → They fail safe to live. That is correct, only uncached. A warning names each timeout.
- **[Risk] A misconfigured gateway makes everything live** (missing model or `EMBEDDING_MODEL`): no cache hits,
  silently costly. → A startup warning names the cause, and `live_data_fail_safe_total` counts the decisions.
  `/healthz` is not changed, because a fail-safe gateway still answers correctly.
- **[Risk] Embeddings from mps and the CPU differ slightly** between the cached training vectors and runtime.
  → The differences are far below the gap between live and static scores. Task 4.4 checks the decision on 200
  validation queries encoded live against their cached vectors.
- **[Trade-off] Every request pays the classification latency,** even when no response cache is configured yet.
  → It is measured in task 4.4. The decision is still needed for logging and is cheap.
- **[Risk] Customer data could reach the prefix through a path other than `build_layout`.** → The layout function
  is the only place that builds provider prompts, and the prefix-hash scenario test guards it.

## Migration Plan

1. Run `make db-migrate` for migration `0005`. Both columns are nullable, so it applies to a live database without
   rewriting rows.
2. Run `make train-live-data` (needs `make data` done), then `make eval-live-data`. Commit the model file and the
   report.
3. Set `EMBEDDING_MODEL` in `.env` (it is already in `.env.example`).

Rollback: revert the change, and downgrade `0005`, which drops the two columns. Without the model file, the
gateway fails safe.
