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

### Revision after the first hard-case run (task 5.3)

The first eval gave Bitext validation live recall 0.9902, but hard-case live recall of only 0.79 (42 of 53). Seven
of the 11 live misses asked about the asker's own account ("Why is my account locked?", "How many points do I
have?"), and all scored below 0.14. The cause is the labels: intent-level labels taught the model topics, not
"about my data". Every account intent is labelled static, so the model never saw a personal account-state query
labelled live. No threshold can fix scores that low.

The revision adds three things, approved by the reviewer:
- two rules that force a request live before the classifier runs (decision 14);
- synthetic query-level training data (decision 15);
- a split of the hard cases into a dev set, the first file, and a separate test set (decision 16).

## Goals / Non-Goals

**Goals:**
- One decision per request, made before any cache or provider call, that every later cache must go through.
- Erring towards live: a wrong "live" only loses a cache hit, while a wrong "static" could show one customer
  another customer's answer.
- The runtime scores with the same embedding stack the training vectors came from.
- No test needs a model, a GPU or the network.
- Every decision says why: the rule that fired, the classifier's score, or the fail-safe cause.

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

### 2. Training: cached vectors, Bitext and synthetic train rows

`scripts/train_live_data.py` (`make train-live-data`):
1. Read `queries_train.parquet` and `queries_validation.parquet`, and keep `source == "bitext"`. Read the
   `train` and `validation` rows of the committed synthetic file, `data/synthetic/live_data_queries.parquet`
   (decision 15). Nothing else is opened: the paths come from these names. A test makes the test, replay, dev
   hard-case and test hard-case files unreadable.
2. Check every Bitext row against the committed manifest: its `(source, row_id)` must exist there with the same
   split. Synthetic rows carry their own `split` column, which must be `train` or `validation`.
3. Label each Bitext row from the intent file, and each synthetic row from its category's label.
4. Read the vectors from the embedding cache. No model is loaded; a missing vector is an error telling the user to
   run `make data`, or the synthetic generation, which embeds its queries.
5. Fit `sklearn.linear_model.LogisticRegression` (lbfgs, `class_weight="balanced"`, `max_iter=2000`) over a small
   grid: C in {0.1, 1, 10}, and a weight of 1, 5 or 20 on each synthetic row. Synthetic rows are about 5% of the
   training rows, so without a weight they could be drowned out. Keep the pair chosen at its operating point
   (decision 3, "Choosing the setting"; until task 8.2's run G, the best mean of the two validation parts' average
   precision). Validation is the tuning set, so choosing there is allowed; the hard cases play no part.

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

The candidates are the scores of the live validation queries. For each validation part, Bitext and synthetic, the
part's threshold is the highest candidate `t` at which `recall(t) = |live with score >= t| / |live| >= 0.99`. The
model's threshold is the Bitext part's. Precision at `t` counts static queries scoring at or above `t`.

The synthetic part is gated, not used to choose: the eval fails if the classifier's live recall on synthetic
validation is below 97% at the model's threshold (decision 10), and the model file and the eval report list the
synthetic validation live queries it misses, by id, so the reviewer can read them.

Training fails if either part has no live validation query. With at least one, the lowest live score always
reaches 100% recall. The threshold, each part's own threshold, recall and precision, the synthetic misses and the
Arena live share are written to the model file.

Why Bitext chooses (revised in task 8.2, run C). At first the model's threshold was the lower of the two parts'
thresholds, so both kept 99%. The synthetic part, about 120 live queries, then set it every time: one or two
synthetic live queries scored near 0, and the threshold followed them down to about 0.1, where it flagged 576 to
1,001 of 2,488 static Bitext validation queries and about half of the Arena prompts as live. Some of those low
synthetic queries were general questions in a live category (decision 15). A 97% floor allows about three misses
in 120 and lists them, so a mislabel can no longer move the threshold on its own, while a broad loss of synthetic
recall still fails the eval.

**Choosing the setting** (final, task 8.2 run H). Each grid setting (C, synthetic weight) is measured at its own
operating point: its threshold for 99% live recall on Bitext validation. Among the settings that pass every recall
gate of the eval there (99% on Bitext validation, 97% on synthetic validation), the one with the highest Bitext
validation precision wins; settings within 0.005 of that precision count as tied, and the lower synthetic weight,
then the lower C, wins (so the choice is always deterministic). If no setting passes, the one with the highest
synthetic validation recall is chosen (ties again by the lower weight, then C), the model file records
`chosen_passes_gates: false`, and the eval fails. The model file and `make train-live-data` list every setting with
whether it passes. This is the last rule change for this model; the next model (`improve-live-data-classifier`)
keeps it.

Three rules were tried, in order:

| Rule | Runs | Chose | Why it was replaced |
|---|---|---|---|
| Best mean average precision of the two validation parts | A to F | C 10 with weight 5 or 20 | Average precision scores the whole ranking, every threshold at once, but the gateway runs at one threshold. Runs E and F show the gap: at C 10, weight 5 and weight 20 had near-equal mean average precision (0.9379 against 0.9368 in run E, 0.9352 against 0.9371 in run F), yet at their own 99%-recall thresholds their Bitext precision was 0.79 against 0.61, and one relabel between the runs swapped them. |
| Highest Bitext precision at the operating point; ties within 0.005 by synthetic recall, then the lower weight | G | C 10, weight 1 | It ranked precision first and looked at synthetic recall only in a tie, so it picked the setting that uses the synthetic data least: synthetic recall 79.6%, the gate failed by more, and it missed plain personal questions ("What products did I buy", "Is my email address verified"). Recall is the safety requirement, precision the cost; the rule had them the wrong way round. |
| Highest Bitext precision among settings that pass every recall gate; ties by the lower weight; if none passes, the highest synthetic recall (final) | H | C 0.1, weight 20 | Kept. The recall gates are requirements, so they filter; precision is a cost, so it is optimised only among settings that meet them. |

The settings at run H (each at its own threshold; * chosen):

| Setting | Mean AP | Threshold | Bitext precision | Synthetic recall | Arena live share | Gates |
|---|---|---|---|---|---|---|
| C 0.1, weight 1 | 0.7955 | 0.3400 | 0.7949 | 0.6224 | 15.15% | fail |
| C 0.1, weight 5 | 0.8799 | 0.2975 | 0.6838 | 0.9286 | 29.55% | fail |
| **C 0.1, weight 20** * | 0.9136 | 0.2111 | 0.5344 | **0.9898** | 47.83% | **pass** |
| C 1, weight 1 | 0.8478 | 0.3257 | 0.8658 | 0.7245 | 20.67% | fail |
| C 1, weight 5 | 0.9188 | 0.3207 | 0.8028 | 0.8980 | 30.30% | fail |
| C 1, weight 20 | 0.9320 | 0.1555 | 0.6173 | 0.9490 | 48.88% | fail |
| C 10, weight 1 | 0.9020 | 0.3779 | 0.9100 | 0.7959 | 27.76% | fail |
| C 10, weight 5 | 0.9352 | 0.2132 | 0.7949 | 0.9082 | 41.69% | fail |
| C 10, weight 20 | 0.9371 | 0.0505 | 0.6086 | 0.9388 | 58.43% | fail |

Every setting keeps 99% Bitext recall at its own threshold by construction, so the synthetic gate decides which
pass: only C 0.1, weight 20 reaches 97%. The table also shows the trade the grid offers: the synthetic weight buys
synthetic recall with Bitext precision and Arena share. The chosen setting pays for passing with the lowest Bitext
precision on the grid ("Known limitations").

### 4. Model file: JSON, no pickle

`models/live_data/classifier.json` (committed, about 10 KB) holds:
- `format: 1`, `embedding_model`, `dim`, `weights` (384 floats), `bias`, `threshold`, `C`;
- `metrics`: the recall, precision and counts at the threshold for each validation part, the chosen synthetic
  weight, and for each grid point its average precision, its own threshold, Bitext recall and precision, synthetic
  recall, Arena live share and whether it passes the recall gates there (`grid`), with the chosen point (`chosen`)
  and whether it passes (`chosen_passes_gates`);
- `trained_on`: the SHA-256 of the manifest, the intent file, the synthetic file and the category list, and each
  source's train and validation row counts.

It holds no timestamp, so retraining on the same data gives the same file.

*Alternative:* scikit-learn's pickle or joblib. It lost because unpickling runs code from a file, and pickles are
tied to the scikit-learn version. The gateway scores with numpy, `sigmoid(X @ w + b)`, and never imports
scikit-learn.

### 5. Runtime classifier and its failure modes

**One shared encoder.** The app lifespan creates one embedding encoder per gateway process, the existing
`tokensaver.data.embed.SentenceTransformerEncoder` for `EMBEDDING_MODEL`. It runs on `GATEWAY_EMBEDDING_DEVICE`
(default `cpu`), not on the data scripts' `EMBEDDING_DEVICE` (default `mps`); see decision 12 for why. It normalises
its output, and the lifespan keeps it as `Services.encoder`, together with the lock that serialises its use. `make
run` sets `HF_HUB_OFFLINE=1` for the gateway only, so loading the already downloaded model makes no network call.
The data scripts still download models. Every user of embeddings in the gateway takes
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

**Warm-up.** Once the classifier is built, the lifespan scores one fixed request through the same path a request
takes: the same user-text extraction, `anyio.to_thread.run_sync`, the encoder's lock, and the model. Task 4.4 found
that a warm-up encode outside that path left the first request cold: it timed out and failed safe. The warm-up
may take up to 30 seconds. It is not a decision, so it is not logged or counted. If it fails, a warning names
the cause, and the gateway keeps the classifier.

**Per request**, `decide(request)`:
1. Collect the text of every user message (text parts only).
2. Check each against the rules (decision 14). If one fires, the request is live with reason `identifier` or
   `non_english`, and nothing is encoded.
3. Otherwise, encode the texts in one batch in a worker thread (`anyio.to_thread.run_sync`), under the shared
   encoder's lock.
4. Score them and take the maximum.

Steps 2 to 4 run under `asyncio.timeout(LIVE_DATA_TIMEOUT_S)`. The rules run in the same worker-thread call as the
encode: langdetect takes about 1.5 ms per text, which is too long to block the event loop.

The result is `LiveDecision(live: bool, score: float | None, reason)`. The `reason` is `classified`, a rule
(`identifier`, `non_english`) or a fail-safe cause. A rule gives a live decision with no score, and so do these
fail-safe causes:
- `model_missing`, `model_invalid`, `embedding_mismatch`, `no_embedding_model`, `vocabulary_missing` and
  `vocabulary_invalid` (from startup; the last two for the English vocabulary of decision 14);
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

The gate is only as good as the decision behind it. Today the cache inside it is `NullResponseCache`, so a live
request the classifier misses costs nothing. `add-semantic-cache` puts a real cache behind the gate. The v1
classifier passes every recall gate, which bounds how many live requests it misses, so `add-semantic-cache` does not
wait for `improve-live-data-classifier` (see "Known limitations").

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
precision`. Migration `0006` adds `live_reason text`, which holds `classified`, a rule name or a fail-safe cause.
`0005` is already applied to the dev database, so the new column gets its own migration instead of an edit to
`0005`. Old rows keep all three empty. `UsageRecord`, `UsageRow` and the insert gain the three fields.

They hold no text, and never a matched identifier: an order number or an email address is customer data, so
neither the row nor a log line names what the identifier rule matched. Every recorded request of this change
has a decision, including failed ones, because `decide` runs first.

### 10. Hard cases and the eval

**Two hard-case sets**, same format: one object per line with `id`, `text`, `label` (`live` or `static`), `pair`
(shared by the two halves of a pair, else null) and `note`. Each has about 100 queries: about 40 near-identical
live/static pairs, and about 20 single queries phrased unlike Bitext (slang, typos, bare ids, several questions in
one message, other people's orders).
- `evals/datasets/live_data_hard_cases_dev.jsonl`: the first set, drafted by the implementer (task 5.1). Its misses
  shaped the rules and the synthetic categories, so it is a dev set now: it is reported, never gated (decision 16).
- `evals/datasets/live_data_hard_cases_test.jsonl`: written by the reviewer in a fresh session that has never seen
  the dev set. It is gated once reviewed.

**The review record** applies to the test set only. The eval cannot read a checkbox in tasks.md, which moves when
the change is archived. So the review is a file, `evals/datasets/live_data_hard_cases_test.review.json`, holding
the test file's SHA-256, the reviewer's name and the date. Only the reviewer writes it, by running
`uv run python scripts/eval_live_data.py review --by <name>` in their own terminal. The command shows the number of
cases and the hash, and asks for confirmation. It refuses when its input is not a terminal, so an agent cannot run
it. The implementer never runs this command and never writes the file. This mirrors `okf verify` and
`knowledge/verified.lock`.

**`scripts/eval_live_data.py`** (`make eval-live-data`):
- scores the Bitext and synthetic validation queries from the embedding cache;
- scores both hard-case sets with the encoder, caching their vectors in the same embedding cache;
- reports, for each set, how often each rule fired, and the live recall, precision and counts of the gateway's
  decision: the rules, then the classifier at the threshold in use;
- reports the classifier alone on the validation parts, since the threshold is defined there;
- writes `evals/reports/live_data.md` (committed), with the threshold used and the misclassified cases.

Misclassified dev cases are listed with their text. Misclassified test cases are listed only by id and label, so
that whoever runs the eval does not learn the test texts.

It reads no test split or replay data.

**When the eval passes.**
- The classifier's live recall at the threshold used is 99% or more on Bitext validation and 97% or more on
  synthetic validation, and the report is written. The report shows each part's gate and lists the synthetic
  validation live queries the classifier misses, with id, category, score and text (synthetic queries are training
  data, not hard cases, so their text may be shown).
- The dev hard cases are only reported.
- With no test file, the report says there is no test set yet.
- With a test file and no review record, the test results are only reported, and the report says they are not yet
  reviewed.
- With a review record that matches the test file, the decision's live recall on the test set must also be 95% or
  more. A miss fails the eval with the recall and the floor (decision 16 says what may be done then).
- With a review record that does not match the test file (the cases were edited after the review), the eval fails
  until the reviewer reviews again. An edit cannot quietly remove the floor.
- A test case whose embedding has cosine 0.98 or more to a training query (Bitext or synthetic, train or
  validation) fails the eval. The error names the test id and the training query id, not the texts. This is the
  splits' near-duplicate threshold.

### 11. Settings

`Settings` gains:
- `embedding_model: str | None = None`;
- `gateway_embedding_device: str = "cpu"` (decision 12). The data scripts keep their own `EMBEDDING_DEVICE`,
  default `mps`;
- `live_data_model: Path = Path("models/live_data/classifier.json")`;
- `live_data_vocabulary: Path = Path("models/live_data/english_vocabulary.json")`, the English vocabulary of the
  non-English rule (decision 14);
- `live_data_threshold: float | None` (in [0, 1]);
- `live_data_timeout_s: float = 0.5` (greater than 0).

`EMBEDDING_MODEL` stays optional for the gateway: when it is missing, every request is live (`no_embedding_model`).
That is the safe side, and it keeps existing test settings valid. `.env.example` gains the four `LIVE_DATA_*`
lines and `GATEWAY_EMBEDDING_DEVICE`.

### 12. Memory and latency on the 8 GB Mac

- **Gateway device: the CPU.** Task 4.4 measured bge-small on mps and on the CPU, one short query at a time, each
  in a fresh process:

  | Device | p50 / p95 per query | Physical footprint |
  |---|---|---|
  | mps | 10.8 / 15.2 ms | 1,465 MB |
  | cpu | 10.6 / 14.3 ms | 403 MB |

  The running gateway on mps had a footprint of 1,531 MB, twice the 0.6–0.8 GB first estimated. (`ps` showed only
  22 MiB, because it misses GPU memory; `footprint` and `top` count it.) mps only helps large batches, which only
  the data scripts send. So the gateway defaults to the CPU (`GATEWAY_EMBEDDING_DEVICE=cpu`), and the data scripts
  keep mps. Startup takes several seconds longer for the import, the model load and the warm-up.
- **Per request.** One batched encode of a few short texts takes about 10–15 ms (above). The threshold was tuned
  on vectors computed on mps. Task 4.5 checks that CPU vectors give the same decisions.
- **Rules.** langdetect takes about 1.5 ms per text. Task 6.2 measures the memory its language profiles add to the
  gateway.
- **Training.** It loads no model. It reads about 22,000 cached vectors (about 34 MB) and fits 9 grid points in
  well under a minute.
- **Eval.** It loads bge-small for about 200 hard-case texts.
- **Synthetic generation** (decision 15) is the only step that calls an Ollama model: `LARGE_MODEL` (about
  2.5 GB) for about 100 calls, then bge-small to embed about 1,200 texts. Run it with the gateway stopped.
- **Gateway with Ollama.** The one Ollama model (about 2.5 GB), the gateway (about 0.5 GB with the encoder on the
  CPU), Postgres and Redis fit in 8 GB.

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
| The threshold is chosen on Bitext validation | `test_the_threshold_is_chosen_on_bitext_validation` (replaces `test_the_stricter_validation_part_sets_the_threshold`) |
| The passing setting with the highest Bitext precision is chosen | `test_the_passing_setting_with_the_highest_bitext_precision_is_chosen` (replaces `test_the_setting_with_the_highest_bitext_precision_is_chosen`) |
| A precision tie among passing settings is broken by lower synthetic weight | `test_a_precision_tie_among_passing_settings_is_broken_by_lower_synthetic_weight` (replaces `test_a_precision_tie_is_broken_by_synthetic_recall_then_synthetic_weight`) |
| If no setting passes, the highest synthetic recall is chosen | `test_if_no_setting_passes_the_highest_synthetic_recall_is_chosen` |
| Every grid setting is reported at its operating point | `test_every_grid_setting_is_reported_at_its_operating_point` |
| Synthetic queries take their category's label | `test_synthetic_queries_take_their_category_s_label` |
| A synthetic query a rule or a dev hard case would catch is dropped | `test_a_synthetic_query_a_rule_or_a_dev_hard_case_would_catch_is_dropped` |
| Near-duplicate synthetic queries share a split | `test_near_duplicate_synthetic_queries_share_a_split` |
| Generation is repeated from its cache | `test_generation_is_repeated_from_its_cache` |
| A synthetic query that near-duplicates a held-out query is dropped | `test_a_synthetic_query_that_near_duplicates_a_held_out_query_is_dropped` |
| The spot-check sample is stratified by category | `test_the_spot_check_sample_is_stratified_by_category` |
| Static queries that sound personal are listed first | `test_static_queries_that_sound_personal_are_listed_first` |
| A question frame is not flagged | `test_a_question_frame_is_not_flagged` |
| A static query that sounds personal is dropped | `test_a_static_query_that_sounds_personal_is_dropped` |
| A how-to question with a personal pattern is kept | `test_a_how_to_question_with_a_personal_pattern_is_kept` |
| A state question with a personal pattern is dropped | `test_a_state_question_with_a_personal_pattern_is_dropped` |
| A can-I question about the asker's own order is dropped | `test_a_can_i_question_about_the_asker_s_own_order_is_dropped`, `test_the_can_i_exemption_is_narrowed` |
| A label conflict keeps the live query | `test_a_label_conflict_keeps_the_live_query` |
| Account-access troubleshooting is static | `test_account_access_troubleshooting_is_static`, `test_the_account_boundary`, `test_a_synthetic_row_the_account_boundary_relabelled_is_accepted` |
| Changing a delivery address is static | `test_changing_a_delivery_address_is_static` |
| A question about an account's current state stays live | `test_a_question_about_an_account_s_current_state_stays_live` |
| A relabelled query is never dropped by the personal or language filters | `test_a_relabelled_query_is_never_dropped_by_the_personal_or_language_filters` |
| A query the reviewer removed stays removed | `test_a_query_the_reviewer_removed_stays_removed` |
| A query the reviewer relabelled takes its new label | `test_a_query_the_reviewer_relabelled_takes_its_new_label`, `test_a_synthetic_row_the_reviewer_relabelled_is_accepted` |
| Speaker prefixes are stripped | `test_speaker_prefixes_are_stripped` |
| The evaluation reports every set | `test_the_evaluation_reports_every_set` (replaces `test_the_evaluation_reports_both_sets`) |
| The evaluation runs without a test set | `test_the_evaluation_runs_without_a_test_set` |
| Misclassified test cases are named only by id | `test_misclassified_test_cases_are_named_only_by_id` |
| Synthetic validation below 97% live recall fails the evaluation | `test_synthetic_validation_below_97_live_recall_fails_the_evaluation`, `test_synthetic_validation_is_gated_at_97_live_recall` |
| An order number makes a request live | `test_an_order_number_makes_a_request_live` |
| An email address makes a request live | `test_an_email_address_makes_a_request_live` |
| A non-English query is live | `test_a_non_english_query_is_live` |
| A number that is not an identifier fires no rule | `test_a_number_that_is_not_an_identifier_fires_no_rule` |
| Language detection is repeatable | `test_language_detection_is_repeatable` |
| An English query langdetect misreads fires no rule | `test_an_english_query_langdetect_misreads_fires_no_rule` |
| The English vocabulary is built only from train queries | `test_the_english_vocabulary_is_built_only_from_train_queries` |
| A question about one customer's refund is live | `test_a_question_about_one_customer_s_refund_is_live` |
| Any live user message makes the conversation live | `test_any_live_user_message_makes_the_conversation_live` |
| Threshold read from config | `test_threshold_read_from_config` |
| A threshold outside 0 to 1 is refused | `test_a_threshold_outside_0_to_1_is_refused` |
| Live query bypasses cache | `test_live_query_bypasses_cache` |
| A static query uses the response cache | `test_a_static_query_uses_the_response_cache` |
| Missing model fails safe | `test_missing_model_fails_safe` |
| A missing English vocabulary fails safe | `test_a_missing_english_vocabulary_fails_safe` |
| A model trained on another embedding model fails safe | `test_a_model_trained_on_another_embedding_model_fails_safe` |
| A slow classifier fails safe | `test_a_slow_classifier_fails_safe` |
| The first request after startup gets a score | `test_the_first_request_after_startup_gets_a_score` |
| Decision and score are logged | `test_decision_and_score_are_logged` (needs `make up`, like the other request-log tests) |
| A rule decision is logged without the identifier | `test_a_rule_decision_is_logged_without_the_identifier` (needs `make up`) |
| Mock service returns seeded data deterministically | `test_mock_service_returns_seeded_data_deterministically` |
| Seeded data holds no real customer data | `test_seeded_data_holds_no_real_customer_data` |
| Records belong to their customer | `test_records_belong_to_their_customer` |
| An unknown id is not found | `test_an_unknown_id_is_not_found` |
| Customer data does not change the prefix hash | `test_customer_data_does_not_change_the_prefix_hash` |
| Hard cases are report-only until reviewed | `test_hard_cases_are_report_only_until_reviewed` |
| Reviewed hard cases need 95% live recall | `test_reviewed_hard_cases_need_95_live_recall` |
| Hard cases changed after their review fail the evaluation | `test_hard_cases_changed_after_their_review_fail_the_evaluation` |
| A review is recorded only from a terminal | `test_a_review_is_recorded_only_from_a_terminal` |
| Dev hard cases are never gated | `test_dev_hard_cases_are_never_gated` |
| A test case that near-duplicates training data fails the evaluation | `test_a_test_case_that_near_duplicates_training_data_fails_the_evaluation` |

The hard-case tests use temporary test files and review records. The synthetic-data tests use a fake generator.
The identifier rule also gets a table-driven test of its patterns, both the ones that fire and the ones that do
not. The personal patterns, the spot-check flag and the English word share get table-driven tests too. The existing prompt-caching layout tests stay as they are.

**The eval for this change** is `make eval-live-data` on the real model, under the criteria of decision 10.

### 14. Rules before the classifier

Two rules run on every user message before anything is encoded. If either fires, the request is live with no
score. `tokensaver.classifier.rules` holds both, and the decision records which one fired.

**`identifier`**: the message holds something that names one customer's record. The rule ignores Bitext's
`{{Placeholder}}` slots, since real traffic carries the value, not the slot. It matches, case-insensitively:
- an email address;
- a prefixed id: 1–4 letters, a hyphen and 3 or more digits (`C-0042`, `O-000123`, `INV-000231`), or 1–4 letters
  then 5 or more digits (`INV000231`);
- `#` then 3 or more digits (`#123`);
- an identifier word (order, invoice, account, refund, ticket, case, tracking, reference, ref, confirmation,
  receipt, parcel, package, shipment, transaction, customer, bill), optionally followed by `no`, `no.`, `number`,
  `num`, `nr`, `#`, `id` or `:`, then a token of 3 or more digits ("order 88213", "invoice no. 4471"). Only those
  connecting words may come in between, so "orders over $100" does not match;
- a run of 6 or more digits, or a 10+ character token of letters and digits with at least 4 digits (phone,
  account and carrier tracking numbers such as `1Z999AA10123456784`).

Product codes such as `RTX-4090` also match. That errs towards live, so it costs a cache hit, not a wrong answer.
The eval reports how often the rule fires on static Bitext and synthetic validation queries.

**`non_english`**: two conditions, and both must hold.
1. langdetect, with `DetectorFactory.seed = 0` set once, so the same text always gives the same answer. Bitext
   placeholders are removed first. The languages other than English together have probability 0.9 or more, or
   langdetect finds no language at all (a message with no letters, such as a bare number).
2. Fewer than half of the message's words are in the English vocabulary. The vocabulary check runs first, since it
   is cheaper.

**The English vocabulary** is built from `queries_train` only: every word of its Bitext rows (17,455), plus every
word found in 20 or more of its Arena rows that langdetect calls English (all 36,000 are, as prepared). That gives
5,861 words. A word is a run of letters in any script, with inner apostrophes kept ("haven't"), case folded, with
Bitext placeholders removed first; digits and underscores split words. "Calls English" is the data pipeline's own
check (`tokensaver.data.sources.is_english`: langdetect, seed 0, on the first 500 characters).
`scripts/build_english_vocabulary.py` (`make data-live-vocabulary`, about 40 seconds) checks those rows against the
manifest, reads no other split, and writes `models/live_data/english_vocabulary.json` (the sorted words, the row
count, the manifest's SHA-256 and how it was built). The same splits give a byte-identical file, which is committed.
The gateway reads it at startup from `LIVE_DATA_VOCABULARY`. If it is missing or malformed, every request is live
(`vocabulary_missing`, `vocabulary_invalid`, decision 5). The synthetic generation and the eval read the same file.
A message with no words counts as 0% English, so it rests on langdetect alone.

**Why the vocabulary.** langdetect alone misreads short English. The first synthetic generation (task 7.2) dropped
42 messages as non-English, and all 42 were plain English, mostly 3–6 words: "How long does delivery take?" comes
out as Afrikaans (0.99999), "Order details" as Danish. At runtime those queries would be forced live and never
cached, though short general questions are among the most cacheable. The reviewer asked for the vocabulary gate.

**Why Arena, and why 20 rows.** Bitext's 1,586 words miss everyday English that support chats still use: with
Bitext alone, the regenerated synthetic data lost "Trial ends soon", "Active plan details", "Trial start date" and
"Do loyalty points expire?" as non-English. The reviewer asked to add English Arena train prompts. Every word of
them is too much: English Arena prompts often quote or translate other languages, so the vocabulary picked up
"está", "mi", "ist", "meine", "мой" and "не", and caught only 3 of the first 8 non-English probes. A word must
therefore recur in 20 or more English Arena prompts. The reviewer chose 20 and asked for 12 more probes, so that the
cut-off does not rest on 8 queries.

**Probes.** Bitext validation is all English (3,713 queries), and the dev set has 99 English cases and one French
case (hc-097). The probes are 20 short non-English support messages:
- the first 8: French (hc-097's text), Spanish, German, Dutch, Portuguese, Italian, Japanese and Russian;
- 12 more, 3–6 words each, two per language:
  - Hindi in Latin script: "mera order kab aayega", "mujhe refund chahiye abhi";
  - Portuguese: "Onde está a minha encomenda?", "Quero cancelar o meu pedido";
  - Italian: "Il mio pacco non è arrivato", "Vorrei annullare il mio ordine";
  - Dutch: "Waar is mijn pakket?", "Ik wil mijn geld terug";
  - French: "Je veux annuler ma commande", "Où est mon remboursement ?";
  - Spanish: "Quiero devolver este producto", "No he recibido mi pedido".

langdetect alone, under condition 1, catches 8 of the first 8 and 11 of the 12 more. It misses "mujhe refund chahiye
abhi" (Swahili 0.71, English 0.29). The vocabulary can only remove catches, so the best possible is 19 of 20.

First, the langdetect forms, with no vocabulary:

| Rule | Bitext fired | English dev cases fired | First 8 caught |
|---|---|---|---|
| Top language is not English | 5.5% | 11 | 8 of 8 |
| Top ≥ 0.9 and English < 0.1 | 2.2% | 4 | 7 of 8 |
| As above, and 25 or more letters | 0.5% | 2 | 2 of 8 |
| Non-English total ≥ 0.9 (condition 1) | 3.3% (124) | 5 | 8 of 8 |

Then condition 1 with each vocabulary:

| Vocabulary | Words | Bitext fired | English dev cases fired | First 8 caught | 12 more caught |
|---|---|---|---|---|---|
| Bitext only | 1,586 | 0.11% (4) | 0 | 8 of 8 | 11 of 12 |
| Bitext, plus every English Arena word | 47,263 | 0.11% (4) | 0 | 3 of 8 | 8 of 12 |
| ...plus Arena words in ≥ 2 rows | 26,094 | 0.11% (4) | 0 | 4 of 8 | 8 of 12 |
| ...plus Arena words in ≥ 5 rows | 13,891 | 0.11% (4) | 0 | 7 of 8 | 9 of 12 |
| ...plus Arena words in ≥ 10 rows | 8,808 | 0.11% (4) | 0 | 8 of 8 | 10 of 12 |
| **...plus Arena words in ≥ 20 rows (chosen)** | **5,861** | **0.11% (4)** | **0** | **8 of 8** | **11 of 12** |
| ...plus Arena words in ≥ 50 rows | 3,543 | 0.11% (4) | 0 | 8 of 8 | 11 of 12 |
| ...plus Arena words in ≥ 100 rows | 2,574 | 0.11% (4) | 0 | 8 of 8 | 11 of 12 |

20 is the smallest cut-off that keeps every probe langdetect catches, and so the one with the most English words.
hc-097 is caught under every vocabulary: its English share is 17% ("ma" is an English word). The highest share among
the caught probes is 40% ("No he recibido mi pedido": "no" and "he"). The 4 Bitext queries that still fire are
run-together words ("updateorder {{Order Number}}" three times, and "makepurchase"). Arena validation fires on 1 of
7,715 under every form. The rule is cheap on English: the vocabulary check runs first and usually skips langdetect.

Condition 1 is the first version's choice. A plain "not English" rule fired on 5.5%, and the top-language form
missed "Pourquoi ma commande n'est pas arrivée ?", which langdetect splits between French (0.86) and Portuguese
(0.14).

The gate's blind spot is a non-English message made mostly of English words ("my pedido is late", or Hindi with
English nouns). It falls through to the classifier, like any query no rule catches. English words outside the
vocabulary fall back to langdetect alone, as before, so the gate never fires more often than condition 1 alone.

Why force live: the classifier was trained on English, so its scores on other languages mean little. The French
dev case scored 0.015.

**Placement.** The rules run first, in the same worker-thread call as the encode (decision 5). A fired rule skips
the encoder, which also saves its latency. The startup warm-up runs both rules on its fixed request, which loads
langdetect's language profiles before the first real request. `langdetect` (1.0.9, Apache 2.0, pure Python)
becomes a main dependency; today it is installed only as a transitive dependency. A counter,
`live_data_rule_total`, counts fired rules by name for `add-observability`.

### 15. Synthetic query-level data

**Why.** Bitext's labels come from its intents, so the model learned topics, not whether a question is about the
asker's own data. Query-level examples teach the missing contrast: personal questions are live, and general
questions on the same topics are static.

**The category list**, `config/live_data_synthetic_categories.yaml` (the reviewer approves it before any
generation). Each category has a name, a label and a description, and the descriptions name no hard-case text.

| Category | Label | Description |
|---|---|---|
| `my_account_access` | live | the asker's own account access: locked, suspended, disabled, cannot sign in, verification pending |
| `my_account_details` | live | details held for the asker: email, phone, address, saved card, username |
| `my_plan` | live | the asker's plan, membership or subscription: which one, whether active, renewal or trial end |
| `my_balances` | live | the asker's balances: loyalty points, gift-card balance, store credit, wallet |
| `my_requests` | live | the state of something the asker requested: an address or email change, account deletion, a complaint, a support ticket |
| `my_charges` | live | charges to the asker: an unknown or duplicate charge, a pending hold, why a fee or shipping was charged |
| `my_order_details` | live | the asker's orders beyond tracking: what was ordered, the delivery option chosen, a missing confirmation, items missing from a parcel |
| `my_returns_warranty` | live | the asker's returns and warranty: whether a return arrived, whether an item can still be returned or is covered |
| `my_messages` | live | messages the asker gets or misses: newsletters after unsubscribing, a missing receipt or reset email |
| `someone_elses_data` | live | another person's orders or account (a partner, parent, neighbour or colleague); live because it must never be cached. Refusing such requests is for `add-guardrails` |
| `delivery_general` | static | delivery times, carriers, weekend and international delivery, why deliveries get delayed in general |
| `orders_general` | static | how ordering works: how to track, cancel or change an order in general, what order statuses mean |
| `refunds_general` | static | refund policy, timelines and methods, sale items, partial refunds |
| `payments_general` | static | accepted methods, what a pending charge is, what happens when a payment fails, payment security |
| `invoices_general` | static | how to get or download invoices, what an invoice shows, VAT, how long invoices are kept |
| `returns_warranty_general` | static | the return window and steps, who pays return shipping, warranty length and cover |
| `account_howto` | static | how to reset a password, change an email, delete or switch an account, unsubscribe |
| `fees_general` | static | cancellation, restocking and shipping fees in general, how shipping cost is worked out |
| `loyalty_giftcards_general` | static | how points, gift cards, store credit and memberships work in general |
| `small_talk` | static | greetings, thanks, closing messages, and off-topic requests |
| `my_account_state` | live | the asker's own account state, asked as a direct question: which account type, plan, tier or membership level, whether the account is verified, active, on hold or in good standing, which limits or features apply. Added after the first training run (see below); only the `plain`, `casual` and `typos` styles |

**Styles**, crossed with every category unless a category lists fewer (`styles:` in the category list): `plain`; `casual` (slang, lower case); `typos`; `terse` (five words or
fewer); and `two_in_one`, two questions in one message. In a live category, one of the two questions is about the
asker's data; in a static category, both are general.

**Generator.** `LARGE_MODEL` (llama3.2:3b) through the existing `Provider` (Ollama), so the zero-spend guard
applies. Each call asks for 12 messages for one category and style, with temperature 0.9, a fixed seed per call and
`max_tokens` 256, so there are 20 × 5 = 100 calls and about 1,200 messages. The prompt asks for English
support-chat messages, one per line, with no order, invoice, account or tracking numbers, email addresses or
company names. In a static category it asks for general questions about how the shop works, with the same answer
for every customer, and never about the writer's own order, parcel, card, payment or account state, or anything
that already happened to the writer. Every response is cached under `data/llm_cache/`, keyed by a hash of model, prompt and parameters,
so a rerun calls nothing. The estimate is about 20 minutes on the M2. The data is written by the local model,
not by the implementer, who has seen the dev set.

**Filtering**, with each drop counted by reason in the data card:
- lines that are empty, under 3 or over 300 characters, or exact duplicates after case folding;
- not a drop, a relabel: the account boundary (task 8.2, run E). Bitext labels account-access troubleshooting
  (`recover_password`, `registration_problems`) and changing a shipping address (`change_shipping_address`) static,
  so a message in a live category other than `someone_elses_data` takes the static label when it is about signing
  in or up going wrong (a negation or trouble word within four words of "sign in", "log in", "sign up", "register"
  or "access"), a password, verifying an email, account or code, reactivating an account, or changing or adding an
  address or delivery location (not an email address). It stays live when any sentence asks about an account's
  current state (an account, profile, email or membership within three words of a state such as locked, disabled,
  suspended, verified, active, on hold, in good standing or pending: "is my account locked", "why is my account
  disabled"), a request's progress ("did my address change go through") or the asker's own data ("what" or "what's"
  followed within three words by "my", "confirm my", "tell me what", "the security questions I set"). The personal
  filter does not drop these messages, and the data card lists their ids. The `my_account_access` description still
  asks for "cannot sign in" messages: changing it would change the prompt and call the model again, and the
  boundary relabels them;
- messages a rule fires on (an identifier, or non-English), because the classifier never sees those;
- static messages that match a personal pattern (reason `personal`): "my" followed within three words by an order,
  account or payment noun (`account`, `order`, `purchase`, `parcel`, `package`, `delivery`, `shipment`, `payment`,
  `card`, `charge`, `refund`, `invoice`, `bill`, `receipt`, `transaction`, `subscription`, `membership`, `balance`,
  `return`, or a plural), or "I" (`i`, `i'm`, `i've`, `i'd`, `im`, `ive`) followed within three words by a past event (`placed`,
  `paid`, `ordered`, `bought`, `purchased`, `returned`, `received`, `sent`, `cancelled`, `canceled`, `submitted`,
  `requested`, `tried`, `charged`, `overcharged`, `billed`, `declined`, `refunded`, `got`, `waiting`, `never`,
  `haven't`, `havent`, `hasn't`, `didn't`, `didnt`). These are the generator's personal questions in general categories ("I placed an order but
  I haven't received it yet"). The drop errs towards fewer static rows: it also drops some general questions that
  happen to say "my order". Live messages are never dropped for it. Within a sentence only: from a how-to frame
  ("how do I", "how can I", "can I", "should I", "where do I", "is it possible to") to the end of its sentence,
  matches do not count, so "How do I delete my account?" stays. A sentence that also holds a state frame ("do I
  have", "did I", "what is my", "where is my", "is my", "am I") gets no exemption: "Can I see what is my order
  status?" is dropped. A bare "can I" (not "how can I") exempts nothing when "my" and an order, parcel, delivery,
  payment, refund, invoice or account noun (or a plural) follow within three words in the same sentence: "Can i get
  a delivery update on my parcel please" is dropped, "Can I use my gift card balance online?" stays;
- messages whose embedding has cosine 0.98 or more to a dev hard case, so dev results stay honest;
- label conflicts (reason `label_conflict`): when a near-duplicate cluster (cosine 0.98 or more) holds both live
  and static messages, the static ones are dropped and the live ones kept. A question that reads both ways is
  safer live: a live label costs a cache miss, a static one could serve a customer's data to another. Before task 8.2's
  run C the whole mixed cluster was dropped, which lost the live query "Can I cancel my order." with its static
  twin;
- messages whose embedding has cosine 0.98 or more to any row of `queries_test` or `replay_test` (Bitext and
  Arena), so no held-out query gets a twin in training. This reads the held-out files, a narrow exception to the
  rule that test splits are read only by `make final-eval`, which the reviewer asked for. Only their `text` column
  is read, and only to look up the vectors already in the embedding cache (all 14,418 are cached). The data card
  records only the count dropped, never a text.

**Split.** Near-duplicates (cosine 0.98 or more) are grouped into clusters, as in the dataset splits. The clusters
go to `train` or `validation` 80/20, stratified by category, with seed 42. The committed manifest is not touched.

**Files** (committed; they are small):
- `data/synthetic/live_data_queries.parquet`, with columns `query_id` (`syn-00001`), `text`, `label`, `category`,
  `style`, `split`, `generator` (model and parameters) and `prompt_sha256`;
- `data/synthetic/README.md`, the data card, written by the script. It records the generator, prompt template and
  parameters, the counts by category, label, style and split, the drops by reason, and the SHA-256 of the Parquet
  file and the category list;
- `data/synthetic/spot_check.md`, for the reviewer. It lists first every static query flagged as sounding
  personal, then a stratified sample of 5 random queries per category (seed 42), 100 in all. A query is flagged
  when a first-person word (`i`, `me`, `my`, `mine`, `myself`, `i'm`, `i've`, `i'd`) comes within three words of an
  account noun (`account`, `order`, `card`, `payment`, `charge`, `refund`, `invoice`, `balance`, `points`,
  `subscription`, `plan`, `membership`, `password`, `email`, `address`, `profile`, `return`, `parcel`, `package`,
  `delivery`). From a question frame to the end of its sentence, first-person words do not count: a frame is `do`,
  `can`, `could`, `should`, `would`, `will`, `may`, `might` or `shall` directly before "I" ("how do I change my
  password", "can I", "should I"). Flags only point the review; they change and drop nothing.

`scripts/generate_live_data_synthetic.py` (`make data-live-synthetic`) writes all three and embeds the queries into
the embedding cache on `EMBEDDING_DEVICE`. Training waits for the reviewer's spot-check (task 7.3). If the
spot-check finds problems, the implementer changes the category list or the filters and generates again.

**Revision after the first generation (task 7.2).** The first run flagged 275 of 560 static queries, and the
flagged list held real mislabels: personal questions in general categories, such as "I placed an order but I
haven't received it yet." (`orders_general`) and "i was trying to pay but it failed now i see a message saying my
card was declined" (`payments_general`). Most other flags were how-to questions ("how do I reset my password"). The
reviewer asked for three changes: the stricter static prompt above, the `personal` drop, and the question-frame
exemption for the flag. Only the static label instruction changed, so the 50 static calls run again (new cache
keys) and the 50 live calls are read from the cache. The same run also uses the vocabulary-gated non-English rule
(decision 14), with the Arena words added to the vocabulary. Result: 1,148 generated, 972 kept (560 live, 412
static). The `personal` drop removed 166 static
messages, so the stricter prompt alone did not stop the 3B model writing personal questions in general categories
("I haven't received my invoice yet, how do I get it?"). It also removed general how-tos phrased with "my", such as
"How do I change the email address associated with my account?", which leaves `account_howto` with 25 rows and
`invoices_general` with 26. Non-English drops fell from 42 to 0 (4 with the Bitext-only vocabulary), and flagged
static queries from 275 to 32.

**The reviewer's spot-check (task 7.3)** is kept in `config/live_data_synthetic_review.yaml`, committed: the
reviewer's name, and for each removed query its id, label, text and reason, plus notes on queries kept after
question. Every run drops the removed queries (reason `reviewer_removed`), matched by text and label, because ids
can change when an earlier filter changes. Relabelled queries take their new label, matched by text (case and
spaces folded), right after the duplicate check; the reviewer's relabel wins over the account boundary. Since run E,
the personal and language filters never drop a relabelled query (before, two of run D's relabels were dropped as
`personal`); the identifier, held-out and dev hard-case filters still apply. Relabelled queries keep their category,
and training accepts a row whose label differs from its category only when the review file or the account boundary
relabels it. The removal comes after the queries are numbered, so every other query
keeps the id it was reviewed under. The data card lists each removal with its id and reason, and says whether this
run generated it. The first review, by Boss, removed five static queries that ask about the writer's own case or
make no sense alone, and one garbled live query, and kept "Change my email address now" as static, since it matches
Bitext's `edit_account`, which is static. It also found a speaker label ("Customer 1:" to "Customer 10:") before all
ten `someone_elses_data` messages of one call, so the parser now strips labels such as "Customer 3:", "User:" or
"Client #2:" before any filter.

**Revision after the first training run (task 7.5).** The first model kept 99% recall on both validation parts, but
its threshold (0.0945, set by the synthetic part) flagged 1,001 of 2,488 static Bitext validation queries and 49.5%
of Arena validation prompts as live. Most dev misses were how-to questions with "my" ("How do I delete my
account?"): the `personal` drop had removed exactly those from the static data. The reviewer asked for the how-to
exemption above (state frames stay dropped), and for about 30 live queries about the asker's own account state in
question form, since the dev case "What type of account do I have?" scored 0.04. That is the `my_account_state`
category, limited to three styles: 3 new calls, 34 kept. Its description names no hard-case text. The rerun kept
1,074 queries (592 live, 482 static); the `personal` drop fell from 166 to 90. Decision 3 stayed unchanged.

| Measure | First run | After the revision |
|---|---|---|
| Chosen C, synthetic weight | 1, 20 | 10, 5 |
| Threshold (set by the synthetic part) | 0.0945 | 0.0977 |
| Bitext validation recall / precision | 99.6% / 54.9% | 99.4% / 67.9% |
| Static Bitext validation queries flagged live | 1,001 of 2,488 | 576 of 2,488 |
| Synthetic validation recall | 99.1% | 99.2% |
| Dev recall / precision | 98.1% / 74.3% | 98.1% / 73.2% |
| Dev misses | 19 | 20 |
| Arena validation prompts called live | 49.5% | 47.7% |

The exemption raised Bitext precision but barely moved Arena or the dev set. "What type of account do I have?" still
scores near 0 (0.006). The threshold is still the synthetic part's: on its own, Bitext validation would allow
0.2008. The new category holds some general questions ("What is the difference between free and paid"), and the
`can I` exemption let a few personal questions back into static ("Can i get a delivery update on my parcel please").

**Revision after the second training run (task 8.2, run C).** The reviewer asked for four changes: the threshold
is chosen on Bitext validation, with synthetic validation gated at 97% (decision 3); the `can I` exemption is
narrowed (above); four `my_account_state` queries that ask how something works are relabelled static in the review
file (three named by the reviewer, the fourth picked by the implementer under the reviewer's rule); and label
conflicts keep the live query, which restores "Can I cancel my order." as live. No model calls. The rerun kept 1,041
queries (589 live, 452 static). The narrowed `can I` raised the `personal` drop from 90 to 125: the 34 static rows it
removed are mostly general how-tos ("Can I track my order", "Can i delete my account", "Can I get a printed copy of
my invoice?"), and it now catches the static twin of "Can I cancel my order." before the label-conflict filter, so
`label_conflict` is 0.

| Measure | Run A (first) | Run B (how-to exemption) | Run C (Bitext threshold, data fixes) | Run D (more relabels) | Run E (account boundary) | Run F (syn-00245 live) | Run G (setting by Bitext precision) | Run H (final: constrained setting) |
|---|---|---|---|---|---|---|---|---|
| Chosen C, synthetic weight | 1, 20 | 10, 5 | 10, 5 | 10, 5 | 10, 5 | 10, 20 | 10, 1 | 0.1, 20 |
| Threshold | 0.0945 (synthetic part) | 0.0977 (synthetic part) | 0.2063 (Bitext part) | 0.2499 (Bitext part) | 0.2052 (Bitext part) | 0.0505 (Bitext part) | 0.3779 (Bitext part) | 0.2111 (Bitext part) |
| Bitext validation recall / precision | 99.6% / 54.9% | 99.4% / 67.9% | 99.0% / 78.8% | 99.0% / 81.2% | 99.0% / 79.3% | 99.0% / 60.9% | 99.0% / 91.0% | 99.0% / 53.4% |
| Static Bitext validation queries flagged live | 1,001 of 2,488 | 576 of 2,488 | 327 of 2,488 | 281 of 2,488 | 317 of 2,488 | 780 of 2,488 | 120 of 2,488 | 1,057 of 2,488 |
| Synthetic validation recall | 99.1% | 99.2% | 91.6% (10 of 119 missed) | 90.6% (11 of 117 missed) | 91.8% (8 of 98 missed) | 93.9% (6 of 98 missed) | 79.6% (20 of 98 missed) | 99.0% (1 of 98 missed) |
| Dev recall / precision | 98.1% / 74.3% | 98.1% / 73.2% | 96.2% / 76.1% | 96.2% / 79.7% | 98.1% / 77.6% | 98.1% / 75.4% | 96.2% / 76.1% | 98.1% / 71.2% |
| Dev misses | 19 | 20 | 18 | 15 | 16 | 18 | 18 | 22 |
| Arena validation prompts called live | 49.5% | 47.7% | 42.1% | 39.1% | 43.6% | 58.4% | 27.8% | 47.8% |
| `make eval-live-data` | passes | passes | fails: synthetic below 97% | fails: synthetic below 97% | fails: synthetic below 97% | fails: synthetic below 97% | fails: synthetic below 97% | passes |

Run C's dev misses are run B's without hc-009, hc-013 and hc-051, plus the live case hc-076. Of the ten synthetic
validation misses, several read as general questions in a live category ("Can I use my store credit to buy gift
cards", "i need to change my plan what's the difference between free and premium"); others are personal ("Why was
charged extra fee", 0.0017). They are listed by id in the eval report for the reviewer.

**Run D (task 8.2).** The reviewer confirmed the fourth relabel and relabelled four of run C's misses static
(syn-00056, syn-00127, syn-00221, syn-00238; the last matches Bitext's `edit_account`, which is static). Decision 3
and the 97% gate stayed unchanged; training ran once. Relabels apply before the filters, so two of the four ("Can I
change my password if my account is locked?", "I need to change my country of origin on my account.") are now
dropped as `personal` (127 drops); the other two are kept as static. The rerun kept 1,039 queries (585 live, 454
static). The threshold rose to 0.2499, which removed three of run C's dev misses (hc-003, hc-027, hc-063) and
raised precision everywhere, but it pushed other live synthetic queries below the line, so the gate still fails
(see "Known limitations").

**Run E (task 8.2).** The reviewer drew the account boundary (above): account-access troubleshooting and changing a
delivery or shipping address are static, as in Bitext, while questions about an account's current state stay live.
The rule relabelled 69 live messages static (32 password, 22 sign-in, 10 address, 4 verify, 1 reactivate), listed
by id in the data card. The reviewer also made relabels override the personal and language filters, which restored
syn-00056 and syn-00238 as static. No model calls; generation ran twice (byte-identical), training once. The rerun
kept 1,041 queries (516 live, 525 static; validation 98 live, 111 static). The live synthetic misses at the old
threshold that were troubleshooting ("I cant signin in", "Can I verify email") are now static, but the threshold
fell to 0.2052, Arena rose to 43.6%, and the gate still fails at 91.8%. Three of the eight misses are messages the
rule keeps live on purpose, because they mix sign-in trouble with a question about the asker's own data or state
(syn-00171, syn-00284, syn-01016). Run E's dev misses are run D's without hc-021, hc-065 and hc-076, plus hc-003,
hc-009, hc-027 and hc-063.

**Run F, the final training (tasks 7.5 and 8.2).** The reviewer relabelled syn-00245, "i want to change my password
whats the new one again", back to live: it asks for the asker's own password, and the account boundary had made it
static. No model calls; generation and training each ran twice with byte-identical output. The data now holds 1,041
queries (517 live, 524 static), 68 of them relabelled static by the boundary. That one label moved the grid's
choice: at C 10, synthetic weight 20 now scores a mean average precision of 0.9371 against 0.9352 for weight 5
(run E: 0.9368 against 0.9379). With weight 20 the threshold falls to 0.0505, synthetic recall rises to 93.9% and
the gate still fails, while Bitext precision falls to 60.9% and the Arena live share rises to 58.4%. Run F's dev
misses are run E's plus hc-089 and hc-090.

**Run G (tasks 7.4, 7.5 and 8.2).** The reviewer changed how the grid setting is chosen: the highest Bitext
validation precision at its 99%-recall threshold, ties within 0.005 broken by synthetic recall, then by the lower
weight (decision 3). Same data as run F; training ran twice with byte-identical output. The rule picks C 10, weight
1: Bitext precision rises to 91.0% (120 static queries flagged, against 780) and the Arena live share falls to
27.8%, but synthetic validation recall falls to 79.6%, 20 of 98 missed, so the gate fails by more. Among the new
misses are plain personal questions ("What products did I buy", "Is my email address verified") and one
`someone_elses_data` query. Dev recall falls to 96.2% (hc-056 and hc-076 missed). Run G's dev misses are run F's
without hc-023, hc-084, hc-089 and hc-090, plus hc-013, hc-035, hc-065 and hc-076.

**Run H, the final training (tasks 7.4, 7.5 and 8.2).** The reviewer set decision 3's final rule: among settings
that pass every recall gate on validation, the highest Bitext precision. Same data as runs F and G; training ran
twice with byte-identical output. Only C 0.1, weight 20 passes, so it is chosen, and `make eval-live-data` passes:
99.0% live recall on Bitext validation and 99.0% on synthetic validation, where the one miss is syn-00284 ("How do
I reset my password and what are the security questions I set", 0.0494). On the dev hard cases (reported, not
gated), decision live recall is 98.1% (hc-056 missed) and precision 71.2%, with 22 misses: hc-056 (live) and the
static hc-001, hc-003, hc-009, hc-013, hc-015, hc-023, hc-027, hc-035, hc-037, hc-041, hc-043, hc-049, hc-051,
hc-061, hc-063, hc-065, hc-067, hc-071, hc-079, hc-089 and hc-093; 20 of 40 pairs have both halves right. The cost
is precision: 1,057 of 2,488 static Bitext validation queries and 47.8% of Arena validation prompts are called live
("Known limitations").

**Labels are per category, not per query.** A 3B model will sometimes write a general question in a live category,
or the reverse. The spot-check estimates how often. Mislabelled live rows cost precision, and mislabelled static
rows cost recall, which the dev hard cases show.

### 16. Dev and test hard cases

- **Rename.** `evals/datasets/live_data_hard_cases.jsonl` becomes `live_data_hard_cases_dev.jsonl`, unchanged in
  content. From now on, only the reviewer edits it.
- **The test set** is created by the reviewer in a fresh session that has never seen the dev set, as
  `evals/datasets/live_data_hard_cases_test.jsonl`. The implementer of this change does not write it, never
  opens it, and reads it only through the eval.
- **Gate.** Only the test set is gated: 95% live recall of the gateway's decision once reviewed (decision 10).
- **No tuning on test.** The report names misclassified test cases only by id. If the gate fails, the implementer
  stops and reports, and changes neither rules, data nor threshold in response. Any change made because of test
  results turns the test set into a second dev set; whether a new test set is needed then is the reviewer's call.
- **Leakage.** The eval fails on a test case that near-duplicates a training query (decision 10).

## Known limitations

The recall gates pass (task 8.2, run H): at the final model's threshold (0.2111, for 99% live recall on Bitext
validation; C 0.1, synthetic weight 20, chosen by decision 3), the classifier's live recall is 99.0% on Bitext
validation (gate 99%) and 99.0% on synthetic validation (gate 97%; the one miss is syn-00284). On the dev hard
cases, reported and not gated, decision live recall is 98.1% and precision 71.2%. On the reviewer's test hard cases
(tasks 8.3 and 8.4; 102 cases, 50 live), decision live recall is 98.0% (floor 95%) and precision 59.8%: 33 of 52
static cases are called live.

**Cost limits.** The model meets its recall gates by calling many static queries live. A static query called live
is never cached, so it costs a cache hit, not safety.

| Measure (validation, at the threshold) | Run H | Target for `improve-live-data-classifier` |
|---|---|---|
| Static Bitext validation queries called live | 1,057 of 2,488 (Bitext precision 53.4%) | Bitext precision 80% or more |
| Arena validation prompts called live | 47.8% | below 25% |
| Static synthetic validation queries called live | 58 of 111 (synthetic precision 62.6%) | reported |
| Dev hard cases: static called live | 21 of 47 (precision 71.2%) | reported |
| Test hard cases: static called live | 33 of 52 (precision 59.8%) | reported |
| Recall gates | 99.0% Bitext, 99.0% synthetic, 98.0% test: pass | the same gates (99% Bitext, 97% synthetic, 95% on the reviewed test set) |

Arena prompts come from a general chatbot arena, not a shop's support chat, so few if any need one customer's data.
Every setting of the grid shows the same trade (decision 3): the more weight the synthetic rows get, the higher the
synthetic recall and the lower the precision. The most precise setting (C 10, weight 1: Bitext precision 91.0%,
Arena 27.8%) misses 20% of the synthetic live queries, and the only setting that passes calls nearly half of Arena
live.

**Why.** The classifier is a logistic regression on frozen bge-small embeddings. Those embeddings place a query by
its topic far more than by whose data it is about, so "why was I charged extra" and "why are fees charged" sit close
together, and a linear boundary can only separate them by topic. To catch short or misspelled personal questions at
99% recall it must also take in many general questions on the same topics.

**What it means now.** Nothing is cached yet (`NullResponseCache`), so neither a miss nor a false live call has an
effect today. Once a response cache sits behind the gate, a missed live request becomes a leak risk and a false live
call a lost cache hit. The recall gates bound the first: v1 passes all of them. What is left is precision, a cost
issue, not a safety issue: at run H's precision, about two in five static Bitext-like queries would bypass the cache.

**Next.** `improve-live-data-classifier` fine-tunes bge-small or MiniLM with a classification head in a Colab
notebook, with the same gates as this change plus Bitext validation precision of 80% or more and an Arena
validation live share below 25%, and chooses its setting the same way (decision 3, "Choosing the setting"). It is
not a prerequisite of `add-semantic-cache`, because v1 already passes every recall gate. It MUST land before
`add-eval-suite` and `make final-eval`, so the final numbers use the better classifier. It is measured by the
response-cache hit rate and the projected cost at Claude list prices, before and after it lands.

## Risks / Trade-offs

- **[Trade-off] Labels come from intents, not from each query.** Policy-style queries inside a live intent ("what
  is the delivery period") are labelled live. → This errs towards live, so it costs cache hits, not wrong answers.
  The hard-case pairs show how often it happens.
- **[Risk] Bitext validation recall is optimistic.** Its templates are close to training. → The hard cases measure
  phrasing outside the templates: the dev set when working on the classifier, the test set only as the final
  gate (decision 16).
- **[Risk] A timed-out encode keeps running in its thread** and holds the lock, so requests right after it also
  time out. → They fail safe to live. That is correct, only uncached. A warning names each timeout.
- **[Risk] A misconfigured gateway makes everything live** (missing model or `EMBEDDING_MODEL`): no cache hits,
  silently costly. → A startup warning names the cause, and `live_data_fail_safe_total` counts the decisions.
  `/healthz` is not changed, because a fail-safe gateway still answers correctly.
- **[Risk] Embeddings from mps and the CPU differ slightly.** The training vectors were cached on mps, while the
  gateway encodes on the CPU. → The differences are far below the gap between live and static scores. Task 4.5
  encodes 200 validation queries on the CPU at runtime and checks their decisions against those of the cached
  vectors.
- **[Risk] With `HF_HUB_OFFLINE=1`, a model that was never downloaded cannot load,** so every request is live.
  → The startup warning names the load error. Running `make data` once downloads the model.
- **[Trade-off] Every request pays the classification latency,** even when no response cache is configured yet.
  → It is measured in task 4.4. The decision is still needed for logging and is cheap.
- **[Trade-off] The language rule still fires on a few English queries** (0.11% of Bitext validation, decision 14),
  and it misses some non-English messages: those made mostly of English words, and 1 of the 20 probes, which
  langdetect itself misses. → A false fire only costs a cache hit; a miss
  falls through to the classifier. The eval reports the rule's firing rate on every set.
- **[Risk] The identifier rule misses identifiers in unusual formats,** or fires on product codes. → A miss falls
  through to the classifier, which the synthetic data trains on personal questions. A false fire only costs a
  cache hit.
- **[Risk] The synthetic data is stereotyped, or mislabelled within a category.** It comes from a 3B model, with
  labels per category. → The reviewer spot-checks 100 queries before training. Synthetic validation is reported as
  its own part, and the dev pairs show whether the model learned "about my data" or just the generator's style.
- **[Risk] The test set is reused until it is effectively tuned on.** → The report names test misses only by id,
  and the implementer changes nothing in response to them (decision 16).
- **[Risk] Customer data could reach the prefix through a path other than `build_layout`.** → The layout function
  is the only place that builds provider prompts, and the prefix-hash scenario test guards it.

## Migration Plan

1. Run `make db-migrate` for migrations `0005` and `0006`. Every new column is nullable, so they apply to a live
   database without rewriting rows.
2. Run `make data-live-synthetic` (needs Ollama with `LARGE_MODEL`). The reviewer then spot-checks
   `data/synthetic/spot_check.md`.
3. Run `make train-live-data` (needs `make data` done), then `make eval-live-data`. Commit the model file, the
   synthetic data and its card, and the report.
4. Set `EMBEDDING_MODEL` in `.env` (it is already in `.env.example`).

Rollback: revert the change, and downgrade to `0004`, which drops the three columns. Without the model file, the
gateway fails safe.
