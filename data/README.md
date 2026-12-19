# Data card: TokenSaver datasets and splits

Written by `scripts/prepare_datasets.py split` when it built the splits. Do not edit by hand: `data/splits/manifest.parquet` is the record of the splits, and its fingerprint below must match it.

## How to use

- Tune only on `queries_train` / `queries_validation` (and `qqp_*`, `chats_*` likewise).
- `queries_test`, `chats_test`, `qqp_test` and `replay_test` are read only by `make final-eval`.
- `replay_test.parquet` holds 3,000 held-out queries; `make final-eval` replays the 1,000 marked `in_final_replay`. PR and nightly evals never read it.
- Report results per source: Bitext and Arena separately (see *What the scores mean*).

## Sources

| Source | Dataset | Commit | Licence | Rows downloaded |
|---|---|---|---|---|
| bitext | `bitext/Bitext-customer-support-llm-chatbot-training-dataset` | `430d1a89bd93bd1fa23c16f29dd53e73f0087443` | cdla-sharing-1.0 | 26,872 |
| arena | `lmarena-ai/arena-human-preference-55k` | `18c298340948c0e7f7727399fd459cca6ce0ca6f` | apache-2.0 | 57,477 |
| qqp | `nyu-mll/glue` | `bcdcba79d07bc864c1c254ccfcedcce55bcc9a8c` | other | 404,276 |

Seed: **42**. Embedding model: `BAAI/bge-small-en-v1.5` on mps (batch 32; sentence_transformers 6.3.0, torch 2.16.0).

## Near-duplicate threshold: cosine 0.98 or more

Queries whose embeddings have a cosine of 0.98 or more share a cluster (transitively), and a cluster never spans two splits; the leakage check uses the same threshold. 0.9 was tried first: it chained whole Bitext intents into single clusters. 0.98 was chosen by reading seeded random same-intent Bitext pairs per cosine band: at 0.98 and above they are trivial variants (identical text, casing, punctuation, polite openings such as "I want help…" / "could you help me…", small typos); below it they are real rephrasings, which may cross splits so the test measures generalisation. Some typo variants fall in [0.97, 0.98) and may cross splits.

| Cosine band | Same-intent Bitext pairs | Identical texts | Sample pair (cosine, intent) |
|---|---|---|---|
| [0.95, 0.97) | 320,436 | 0 | 0.966 `cancel_order`: "i try to cancel order {{Order Number}}" / "I have a probllem with canceling order {{Order Number}}"<br>0.953 `registration_problems`: "I want assistance to notify of a sign-up error" / "can you help me notifying of a sign-up issue?" |
| [0.97, 0.98) | 105,538 | 0 | 0.972 `check_refund_policy`: "help me to see in what situations can i request a refund" / "wanna see in which situations can i ask for a refund"<br>0.971 `check_refund_policy`: "can I see in what situations can I request to be reimbursed?" / "help me see in what situations can I request reimbursements" |
| [0.98, 0.99) | 66,632 | 0 | 0.987 `newsletter_subscription`: "want help to sign up to the company newsletter" / "can you help me sign up to the company newsletter?"<br>0.989 `cancel_order`: "I want help to cancel purchase {{Order Number}}" / "help to cancel purchase {{Order Number}}" |
| [0.99, 1.00] | 36,950 | 4,670 | 0.999 `cancel_order`: "I have problems with cancelling purchase {{Order Number}}" / "I have problems with canceling purchase {{Order Number}}"<br>0.992 `check_refund_policy`: "I want to check in which cases can I request reimbursements" / "help me to check in which cases can I request reimbursements" |

## What the scores mean

Bitext is templated: many questions are the same request in different wording, and rephrasings below 0.98 are allowed in different splits. Paraphrase-level overlap between Bitext train and test is therefore unavoidable, and Bitext scores are optimistic. Arena (largest cluster 0.2% of its queries) is the harder, more honest test. Later reports give results per source.

## Prepared rows and what was left out

- Bitext: 26,872 queries, one per row (no row left out).
- Arena: 57,477 conversations; 52,429 kept as queries (English first turns of 1 to 2,000 characters). Left out: 3,407 not English, 1,641 too long, 0 empty, 0 unparseable.
- Arena chats: 6,810 English conversations with two or more user turns; 148 left out because their first turn is in the replay set, 202 because their first turn was not kept as a query (too long).
- QQP: a seeded sample of 40,000 labelled pairs from GLUE train and validation.

## Rows per split

| Source | train | validation | test | replay | of which `in_final_replay` |
|---|---|---|---|---|---|
| bitext | 17,455 | 3,713 | 3,704 | 2,000 | 667 |
| arena | 36,000 | 7,715 | 7,714 | 1,000 | 333 |
| arena_chat | 4,331 | 1,089 | 1,040 | 0 | 0 |
| qqp | 28,006 | 6,004 | 5,990 | 0 | 0 |

## Split balance per stratum

70/15/15 within each Bitext intent (Arena is one stratum), every cluster whole, each query counted in its own stratum. A cluster larger than 15% of its stratum goes to train. The check: every stratum's largest cluster fits in train, validation and test each hold at least 10%, and strata without such a cluster are within 2 points of 70/15/15.

| Stratum | Rows | Largest cluster | train | validation | test |
|---|---|---|---|---|---|
| arena | 51,429 | 0.2% | 70.0% | 15.0% | 15.0% |
| cancel_order | 924 | 49.9% (to train) | 75.3% | 12.3% | 12.3% |
| change_order | 923 | 6.1% | 70.0% | 15.1% | 15.0% |
| change_shipping_address | 900 | 4.8% | 70.0% | 15.0% | 15.0% |
| check_cancellation_fee | 879 | 5.7% | 70.0% | 15.0% | 15.0% |
| check_invoice | 925 | 16.5% (to train) | 69.9% | 15.0% | 15.0% |
| check_payment_methods | 924 | 5.3% | 70.0% | 15.0% | 14.9% |
| check_refund_policy | 923 | 36.4% (to train) | 70.0% | 15.1% | 15.0% |
| complaint | 925 | 1.1% | 69.9% | 15.0% | 15.0% |
| contact_customer_service | 925 | 11.8% | 69.9% | 15.0% | 15.0% |
| contact_human_agent | 925 | 3.9% | 69.9% | 15.0% | 15.0% |
| create_account | 923 | 5.0% | 70.0% | 15.1% | 15.0% |
| delete_account | 921 | 5.4% | 70.0% | 15.0% | 15.0% |
| delivery_options | 921 | 5.1% | 70.0% | 15.0% | 15.0% |
| delivery_period | 925 | 4.0% | 69.9% | 15.0% | 15.0% |
| edit_account | 925 | 2.5% | 69.9% | 15.0% | 15.0% |
| get_invoice | 925 | 11.6% | 69.9% | 15.0% | 15.0% |
| get_refund | 923 | 3.1% | 70.0% | 15.1% | 15.0% |
| newsletter_subscription | 925 | 9.3% | 69.9% | 15.0% | 15.0% |
| payment_issue | 925 | 18.4% (to train) | 69.9% | 15.0% | 15.0% |
| place_order | 924 | 1.4% | 70.0% | 15.0% | 14.9% |
| recover_password | 921 | 1.3% | 70.0% | 15.0% | 15.0% |
| registration_problems | 925 | 20.2% (to train) | 69.9% | 15.0% | 15.0% |
| review | 923 | 3.5% | 70.0% | 15.1% | 15.0% |
| set_up_shipping_address | 923 | 6.0% | 70.0% | 15.1% | 15.0% |
| switch_account | 925 | 15.7% (to train) | 69.9% | 15.0% | 15.0% |
| track_order | 921 | 23.0% (to train) | 70.0% | 15.0% | 15.0% |
| track_refund | 924 | 5.4% | 70.0% | 15.0% | 14.9% |

Cluster sizes (Bitext and Arena queries): 1: 50,205, 2-5: 5,448, 6-20: 691, 21-100: 148, 101-1000: 17, >1000: 0.

QQP pairs: train / validation / test 70.0% / 15.0% / 15.0%; duplicate share 36.8% / 36.8% / 36.8% (sample 36.8%); 32,577 pair groups, the largest 193 pairs.

## Leakage check

- Clusters in more than one split: **0**.
- Replay queries found in another split: **0** by id, **0** by normalised text.
- Highest replay cosine: **0.979996** with train/validation, **0.979957** with test (must be below 0.98).
- QQP question groups in more than one split: **0**.

## Peak memory and run time

Limit: 2 GiB per step. Each step runs in its own process.

| Step | Peak memory | Run time |
|---|---|---|
| prepare | 478 MiB | 91 s |
| embed | 1,598 MiB | 181 s |
| split | 908 MiB | 30 s |

## Fingerprints (SHA-256)

Checked by every later run of the split step; a mismatch is an error, never a silent rebuild.

| Item | Hashed over | SHA-256 |
|---|---|---|
| `raw/arena/train.csv` | file bytes | `0692154aaf20fc6649090c3f49b6b5dd1e693a765ecb5f0856ae0da5946f5be2` |
| `raw/bitext/bitext-430d1a89bd93.parquet` | file bytes | `c8f486af921a7306d82871625deb03ed629935c0bd19017742d5fdb4b242c154` |
| `raw/qqp/qqp/train-00000-of-00001.parquet` | file bytes | `4d6f02e643f7c36e9a4f7d4971a5ee9bd74063a319452fe6c87850c739774cd7` |
| `raw/qqp/qqp/validation-00000-of-00001.parquet` | file bytes | `efd86a539c412d74874ee451573d7bd142f56c47fe36de033b9f367d8bb0fa71` |
| `prepared/bitext_queries` | content (rows sorted by id, JSON lines) | `f76964c0818a88db8b9835261d6348dec66bd7c301b7db4da006674330bc83d8` |
| `prepared/arena_queries` | content (rows sorted by id, JSON lines) | `f342c4bc68636a0bef91f65b07397dc05d4f6ecbdd6544227173e3b10c88af8d` |
| `prepared/arena_chats` | content (rows sorted by id, JSON lines) | `39bb31201c78f6a6bd09be51d9879884d6bc3a9b93a725601034df013b14d369` |
| `prepared/qqp_pairs` | content (rows sorted by id, JSON lines) | `9f121dee0e0bb6868ed7ded9792365f2624a028b99520f9c099bcbff0f07c868` |
| `embeddings/BAAI/bge-small-en-v1.5` | float32 vectors in id order (recorded, not enforced) | `73f914475e7cb5fc040e72864a8d96d14f2ea2c3b27953f0dccbec0c4870f66c` |
| `manifest` | file bytes | `02a38d85fc02d129b8770e5dd74a75dd2f9b3e1344ea5e2534115ed453812cd5` |
