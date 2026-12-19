# Proposal: add-datasets-and-splits

## Why

The router, the semantic cache, context compression and every eval need the same data, and the project's 50%
saving claim is only credible if nothing tuned on that data leaks into what it is tested on. Bitext's answers are
written from templates, so the same question appears many times with small wording changes: a random split would
put near-copies of a test query into training. This change builds the datasets once, splits them by
near-duplicate cluster, and sets aside a replay set that no other split touches, before any later change starts
tuning.

## What Changes

- **Downloads at pinned revisions** into `data/raw/` (not committed), each with a `REVISION` file (commit hash,
  row count, licence):
  - Bitext customer support, all 26,872 rows (the existing `scripts/download_bitext.py`, which now reuses the commit
    in its `REVISION` file unless `--revision` names another);
  - `lmarena-ai/arena-human-preference-55k` (`train.csv`, Apache-2.0);
  - GLUE QQP train and validation (`nyu-mll/glue`, config `qqp`; GLUE lists its licence as "other", from Quora's
    terms). Its unlabelled test split is not used.
- **Prepared datasets** as Parquet in `data/processed/` (not committed):
  - Bitext queries: every row's instruction, intent and category;
  - Arena queries: the first user turn of each English conversation (language detected with a fixed seed);
  - Arena multi-turn chats: every English conversation with two or more user turns, all turns kept, for the
    compression tests of `add-context-compression`;
  - QQP pairs: a seeded sample of 40,000 labelled pairs from GLUE train and validation.
- **Embeddings** with `EMBEDDING_MODEL` (bge-small) on `EMBEDDING_DEVICE` (mps, CPU fallback) in batches of at
  most 32, cached on disk so later steps never embed twice and a rerun reads the same vectors.
- **Near-duplicate clusters:** queries whose cosine similarity is 0.98 or more share a cluster, transitively.
  The threshold was chosen from samples of same-intent pairs per cosine band (design decision 5): at 0.98 and
  above pairs are trivial variants, below it real rephrasings, which may cross splits.
- **Replay holdout:** 3,000 queries (2,000 Bitext, stratified by intent, and 1,000 Arena) taken as whole clusters
  before splitting, into `data/processed/replay_test.parquet`. A seeded, proportional subset of 1,000 of them
  (667 Bitext, 333 Arena) is marked `in_final_replay`: that subset is what `make final-eval` replays, so the
  final replay stays within the 1,000-query limit of the M2, while all 3,000 stay out of every other split.
- **Splits:** the remaining Bitext and Arena queries go to train, validation and test (70/15/15), grouped so a
  cluster never spans two splits and stratified by Bitext intent (Arena is one stratum). A cluster larger than the
  validation or test share goes to train; a balance check requires every intent's largest cluster to fit in train
  and validation and test to keep at least 10% each. Each multi-turn chat takes
  the split of its first turn; chats whose first turn is in the replay set are left out.
- **QQP pair splits:** the 40,000 pairs are split 70/15/15 so that no question cluster spans two splits,
  stratified by the duplicate label. They are kept apart from the query splits.
- **Committed record of the splits:** `data/splits/manifest.parquet` (source, row id, cluster id, split, in final
  replay; a few MB, no text) and the data card `data/README.md`: sources, revisions and licences, counts per split and per
  source, the leakage check result, the seed, the peak memory of the run, and SHA-256 fingerprints of the raw
  files, prepared datasets, embeddings and manifest.
- **The manifest decides:** when it exists, the split step takes every assignment from it and only checks and
  materialises. New splits are computed only when there is no manifest. Changed source data (a fingerprint that
  differs from the card), or a rebuild that disagrees with the manifest, is an error, never a silent overwrite.
  Making new splits means deleting the manifest, a reviewed step.
- **Memory:** every step keeps peak memory under 2 GB, measures it, and fails if it goes over.
- `make data` runs the whole pipeline; `make data-bitext` stays as it is.
- CLAUDE.md and README document the datasets, the replay subset and the commands.

## Capabilities

### New Capabilities
- `dataset-splits`: downloading and preparing the Bitext, Arena and QQP datasets at pinned revisions, clustering
  near-duplicates, the grouped and stratified train/validation/test splits, the replay holdout and its final
  subset, the QQP pair splits, the leakage check, the memory limit, and the committed manifest and data card.

### Modified Capabilities
- None. No gateway behaviour changes.

## Impact

- **Depends on** `add-okf-knowledge-bundle` (archived): `scripts/download_bitext.py`, the pinned Bitext revision
  (`430d1a89…`, which the knowledge bundle cites) and the `datasets` dev dependency are reused. The one change to
  `download_bitext.py`: a rerun keeps the pinned commit instead of moving to the newest.
- **Used by later changes:** `add-live-data-bypass` and `add-model-router` (Bitext intents and the train and
  validation splits), `add-eval-datasets` (validation and test), `add-semantic-cache` (QQP pair splits),
  `add-context-compression` (multi-turn chats), and `add-eval-harness` / `make final-eval` (the replay set and
  its `in_final_replay` subset).
- **New code:** `src/tokensaver/data/` (preparation, embedding, clustering, splitting, leakage check, data card),
  `scripts/download_datasets.py` (Arena and QQP) and `scripts/prepare_datasets.py` (one subcommand per step).
- **New dependencies** (dev group, used only by the data scripts): `sentence-transformers` (brings `torch`) and
  `langdetect`.
- **New env var:** `EMBEDDING_BATCH_SIZE` (default 32, at most 32). `EMBEDDING_MODEL` and `EMBEDDING_DEVICE` are
  already in `.env.example` and are read for the first time.
- **New folders and files:** `data/raw/arena/` and `data/raw/qqp/` (ignored); `data/processed/*.parquet` and
  `data/processed/embeddings/` (ignored: `.gitignore` gains `data/processed/*` with `.gitkeep` kept);
  `data/splits/manifest.parquet` and `data/README.md` (committed).
- **New Make target:** `make data`.
- **Machine:** about 70,000 queries and up to 80,000 QQP questions to embed with a 33M-parameter model: an
  estimated few minutes on mps, about half an hour on the CPU fallback, measured in the tasks. No Ollama model is
  loaded, no LLM is called and no money is spent.

## Out of scope

- Labels, LLM generations, judging and Colab notebooks (`add-eval-datasets`, `add-eval-harness`).
- Deciding which intents need live data (`add-live-data-bypass`) and training the router (`add-model-router`).
- The eval runner and `make final-eval` itself; this change only marks the replay subset it will use.
- Semantic-cache thresholds (`add-semantic-cache`) and compression (`add-context-compression`).
- Any gateway setting, endpoint or runtime use of the embeddings.
