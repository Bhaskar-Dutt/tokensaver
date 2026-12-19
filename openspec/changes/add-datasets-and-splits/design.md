# Design: add-datasets-and-splits

## Context

The motivation is in proposal.md (Why). This design covers the current state that shapes the approach.

- `scripts/download_bitext.py` already pins Bitext. It records dataset id, commit, licence, row count, intents and
  categories as JSON in `data/raw/bitext/REVISION`, and saves a Parquet copy. The knowledge bundle cites commit
  `430d1a89bd93bd1fa23c16f29dd53e73f0087443`. Today a rerun without `--revision` moves to the newest commit.
- `lmarena-ai/arena-human-preference-55k` at `18c298340948c0e7f7727399fd459cca6ce0ca6f`:
  - one `train.csv` of 184 MB, Apache-2.0, not gated;
  - columns `id, model_a, model_b, prompt, response_a, response_b, winner_*`. `prompt` and `response_*` are JSON
    lists, one entry per turn;
  - no language column.
- `nyu-mll/glue` at `bcdcba79d07bc864c1c254ccfcedcce55bcc9a8c`:
  - `qqp/train` (363,846 pairs, 33.5 MB) and `qqp/validation` (40,430 pairs, 3.7 MB) as Parquet, with columns
    `question1, question2, label, idx`;
  - the test split has no labels.
- `.env.example` already has `EMBEDDING_MODEL=BAAI/bge-small-en-v1.5` and `EMBEDDING_DEVICE=mps`. The gateway's
  `Settings` requires database and provider settings that a data script has no use for.
- `.gitignore` covers `data/raw/*` and `data/llm_cache/*`, not `data/processed/`.
- Available dev dependencies: `datasets`, which brings `pyarrow`, `pandas`, `numpy` and `huggingface_hub`.
  mypy already ignores missing types for `datasets` and `pyarrow`.
- Limits: an M2 with 8 GB of RAM; Ollama holds one model; this pipeline must peak under 2 GB.

## Goals / Non-Goals

**Goals:**
- Splits that are the same on every machine, from the same downloads, cached embeddings and seed.
- Leakage is impossible by construction and still checked after the fact.
- Every step streams or works in blocks, so memory does not grow with the square of the row count.
- The split logic is pure functions over arrays, tested with small synthetic embeddings and no model.

**Non-Goals:**
- Recomputing embeddings deterministically on a new machine. mps kernels do not promise bit-identical
  results. The committed manifest is the record of the splits (decision 10), so a new machine reuses it instead
  of recomputing. The embedding cache only makes a rebuild on the same machine identical.
- Making the splits independent of the embedding model. A change of `EMBEDDING_MODEL` is a new data version.
- Using QQP's own train/validation boundary. Both are pooled and resplit by cluster.

## Decisions

### 1. Separate steps, one process each

`scripts/prepare_datasets.py` has three subcommands, and `make data` runs them in order after the downloads:

| Step | Reads | Writes |
|---|---|---|
| `prepare` | `data/raw/{bitext,arena,qqp}` | `data/processed/{bitext_queries,arena_queries,arena_chats,qqp_pairs}.parquet` |
| `embed` | the prepared queries and QQP questions | `data/processed/embeddings/` |
| `split` | prepared files, embeddings, and the committed manifest and card if present | split files; `data/splits/manifest.parquet` and `data/README.md` only when no manifest exists |

Each step is its own process so that each step's peak memory can be measured. A process's peak (`ru_maxrss`)
never goes down, so measuring in one process would report only the largest step.

Every step writes a small `data/processed/.steps/<step>.json` with its peak memory and input hashes, and it writes
that file only after its peak check passes. `split` reads these files for the data card, and refuses to run when
the recorded inputs no longer match.

Library code lives in `src/tokensaver/data/`:
- `sources.py` — Arena parsing, language filter, QQP sample;
- `embed.py`;
- `cluster.py`;
- `splits.py` — replay, grouped stratified split, QQP split;
- `leakage.py`;
- `card.py`;
- `memory.py`;
- `settings.py`.

The scripts only parse arguments and call these modules.

*Alternative:* one long process with an in-process memory tracker (`tracemalloc`). It lost because `tracemalloc`
does not see torch's native allocations or memory mapped files.

### 2. Downloads: files at a commit, not `load_dataset`

`scripts/download_datasets.py arena|qqp` calls `HfApi().dataset_info(revision=…)` for the commit and licence, then
`hf_hub_download(..., revision=sha, local_dir=data/raw/<source>)` for the exact files:
- Arena: `train.csv`;
- QQP: the two qqp Parquet files.

`load_dataset` would build a second Arrow copy in `~/.cache` and, for Arena, parse the whole CSV into memory.
The row count comes from Parquet metadata, or for the CSV from a streaming count.

All three downloaders share one rule: when `data/raw/<source>/REVISION` exists and `--revision` is not given,
they download the recorded commit. `download_bitext.py` gains this rule and keeps its output format. Tests mock
`HfApi` and `hf_hub_download`.

### 3. Preparing Arena in chunks

The CSV is read with pandas in chunks of 5,000 rows (`usecols` without the winner columns). For each row:
1. `json.loads` the `prompt` list. Rows that fail to parse, or whose result is not a list of strings, are counted
   as `unparseable`.
2. Detect the language of the first turn, skipping turns that are empty after stripping. Detection uses
   `langdetect` with `DetectorFactory.seed = 0`, on the first 500 characters, keeping `en` only. If detection
   raises an exception (text with no letters), the row is counted as `not_english`.
3. Arena queries: first turns of 1 to 2,000 characters. Longer turns are counted as `too_long`, because one
   pasted document does not represent a support query and costs memory and embedding time.
4. Arena chats: conversations with two or more user turns, stored as a list of turns, each with `user` and the
   `response_a` text. Response A is the turn's assistant message in the transcript. Both responses are kept only
   in the raw file.

Drop counts by reason go into the step file and the data card. A query's `query_id` is `arena-<id>`. Bitext ids
are `bitext-<row index at the pinned commit>`, and QQP ids `qqp-<glue split>-<idx>`.

*Alternatives for language detection:*
- `lingua` lost: its accurate mode loads about 1 GB of models.
- fastText `lid.176` lost: a 126 MB model download and a compiled extension.

`langdetect` is pure Python, small, and deterministic once seeded. It is slower, about 1 to 2 minutes for 55,000
prompts, which is acceptable for a pipeline run a few times.

### 4. Embeddings: sentence-transformers, cached by text

`DataSettings` (pydantic-settings, in `tokensaver.data.settings`) reads only:
- `EMBEDDING_MODEL` (required, no default in code);
- `EMBEDDING_DEVICE` (default `mps`);
- `EMBEDDING_BATCH_SIZE` (default 32, validated to be between 1 and 32).

If `torch.backends.mps.is_available()` is false, the step logs a warning and uses the CPU.

Each text is embedded once, as written, without bge's retrieval instruction, because similarity here is
symmetric. Vectors are L2-normalised, stored as float32 and cached under
`data/processed/embeddings/<model-slug>/`:
- `vectors.f32`, a file appended to batch by batch;
- `index.parquet`, mapping the SHA-256 of each text to its row number.

A text already in the index is never sent to the model, which is how a rerun reads the same vectors. Exact
duplicate texts share one vector.

`sentence-transformers` is imported inside `embed.py` only, so the gateway and the unit tests never import torch.
Tests use a fake encoder.

*Alternatives:*
- `fastembed` (ONNX Runtime, no torch, smaller) lost: it runs on CPU only, and the project fixes mps for
  embeddings.
- Plain `transformers` with hand-written pooling lost: more code to get bge's CLS pooling and normalisation right,
  for the same dependencies.

**Cost on the 8 GB Mac:**
- Memory: the model is 33M parameters, about 130 MB of weights. Importing torch brings the process to about
  0.5–0.8 GB resident.
- Vectors: about 70,000 queries plus up to 80,000 QQP questions × 384 dimensions × 4 bytes is about 230 MB.
  They are read by memory map, so only the pages in use are resident.
- Time: an estimated 2 to 5 minutes on mps, about 30 minutes on the CPU. Both are measured and recorded in task
  3.4.
- Ollama: no Ollama model is loaded by this pipeline, so the one-model limit is never in play. The pipeline does
  not depend on Ollama running. The README advises not running a replay in parallel, since that would load a
  3B model next to torch.

### 5. Clusters: connected components at 0.98 or more

Two queries are linked when the dot product of their normalised vectors is 0.98 or more. A cluster is a
connected component of these links (single linkage).

Components, rather than greedy "leader" clusters, are what make the leakage guarantee hold by construction: two
queries at 0.98 or more are always in the same cluster, so no split can hold a near-duplicate of another split's
query.

**Why 0.98, not 0.9.** The first measurement (task 3.5) showed that at 0.9 bge-small chains whole Bitext intents
together. For 25 of 27 intents the largest cluster held 86–99.9% of the intent, and one component spanned four
order intents (5,332 queries). Same-intent pairs average cosine 0.80, and 2.1 million Bitext pairs exceed 0.9.
Average linkage within each intent at 0.9 still left 17 intents over 15%, and gave 93.9% of queries a neighbour
above 0.9 in another cluster.

The threshold was then chosen from evidence: the reviewer read 10 seeded random same-intent pairs from each band
[0.95, 0.97), [0.97, 0.98), [0.98, 0.99) and [0.99, 1.0]:
- pairs at 0.98 and above are trivial variants: identical text, casing, punctuation, polite openings
  ("I want help…" / "could you help me…") and small typos;
- pairs below 0.98 are real rephrasings, which are allowed to cross splits, so the test measures generalisation.

Some typo variants fall in [0.97, 0.98) and may cross splits. The data card states this.

**Float rounding.** Cosines are float32 dot products, and different block shapes can round the same pair
differently in the last bits. The leakage check therefore flags a replay pair only at 0.98 + 1e-5 or more, so a
pair the clustering left just below 0.98 is not reported as a leak by a rounding difference.

Computation:
- vectors are processed in row blocks of 512 against all later rows (`block @ X[start:].T`, float32): 512 × 70,000 ×
  4 bytes ≈ 143 MB per block;
- every pair above the threshold is merged in a vectorised union-find over integer row numbers: each root points
  to the smaller of the two roots (`np.minimum.at`), and paths are compressed by pointer jumping;
- the cluster id is the smallest `query_id` in the component, compared as a string, so the result does not depend
  on row order.

Bitext and Arena queries are clustered together, so an Arena prompt that copies a Bitext query lands in that
query's cluster. QQP questions are clustered separately (decision 8).

About 70,000² / 2 pairs × 384 dimensions is roughly 1 TFLOP, an estimated 20 to 60 seconds with numpy's
Accelerate BLAS on the M2.

### 6. Replay holdout first, then grouped stratified splits

**Replay holdout.** Strata are the 27 Bitext intents plus one `arena` stratum. A cluster's stratum is the most
common stratum among its members (ties go to the alphabetically smallest).

Bitext quotas:
- 2,000 queries are divided among intents by share of Bitext rows, using the largest-remainder method, so the
  quotas sum to exactly 2,000;
- candidate clusters contain only Bitext queries;
- a candidate is taken if adding all its members keeps every intent at or under its quota.

Arena takes clusters containing only Arena queries until exactly 1,000.

Candidates are visited in an order shuffled by `numpy.random.default_rng(seed)`, after sorting by cluster id so the
shuffle does not depend on input order. If a quota cannot be met exactly, the step stops with an error naming the
quota and the shortfall. This happens only if few small clusters are left, which the size check in task 3.5 shows
first.

The `in_final_replay` subset uses a second generator seeded from `seed + 1`:
- 667 Bitext, proportional by intent with largest remainder again;
- 333 Arena;
- chosen per query, since all 3,000 are already out of every other split.

**Splits.** One pass over all clusters, not one per stratum: a few clusters mix two intents (for example
`get_invoice` and `check_invoice`), and each member must be counted in its own intent. Assignment:
1. Clusters are sorted by id, shuffled with the seeded generator, then stably sorted by size, largest first.
2. A cluster holding more than 15% of its majority stratum (more than the validation or test share) goes to train.
3. Any other cluster goes to the split where its members' strata are furthest below 70/15/15. That is the
   member-weighted sum of each stratum's relative shortfall. Splits that can take the whole cluster without
   overshooting any member stratum's target are preferred.

**Balance check** (before anything is written). For each stratum:
- its largest cluster fits in train, that is at most 70% of the stratum;
- validation and test each hold at least 10%;
- a stratum whose clusters are all at most 15% of it is within 2 points of 70/15/15.

A miss fails the run with the stratum and its shares.

Measured at 0.98 on the real data, 27 of 28 strata come out within ±2 points. The exception is `cancel_order`,
whose two templated groups (about 46% and 23% of the intent) both go to train, giving 75.3/12.3/12.3. It passes
the check, and the card lists it with the reason.

**Chats.** A chat takes the split of the Arena query with the same `id` (its first turn). If that first turn was
not kept as a query (over 2,000 characters), the chat is left out and counted, so no unclustered text enters a
split.

*Alternative:* scikit-learn's `StratifiedGroupKFold`. It lost because it adds a dependency, cannot produce
70/15/15 directly (only equal folds), and does not hold out the replay set first.

### 7. Leakage check before anything is written

`split` builds every assignment in memory (ids, cluster ids and split names only, a few MB), then runs the checks
in `leakage.py`:
1. clusters found in more than one split, including replay;
2. replay query ids, and replay texts after normalisation (Unicode NFKC, lower case, collapsed whitespace), found
   in train, validation or test;
3. the highest cosine between any replay vector and any train or validation vector, and separately test, computed
   in blocks like decision 5. It must be below 0.98, the clustering threshold, with the float margin of decision
   5.

The same checks run on the QQP split for question clusters.

Any failure raises with the offending cluster, ids and splits, before any output file is opened. Outputs are then
written to temporary names and renamed into place, so a failed run never leaves a half-written manifest. With a
committed manifest present, the same checks run on the manifest's assignment (decision 10).

Checks 2 and 3 are redundant with check 1 by construction. They are kept because they test the data, not the code
that built it.

### 8. QQP pairs grouped through their questions

From the pooled train and validation pairs, 40,000 are sampled without replacement using
`default_rng(seed).choice`, over rows sorted by `qqp_id`.

Grouping:
1. the distinct question texts are embedded and clustered as in decision 5, at the same 0.98 threshold;
2. each pair links the clusters of its two questions;
3. a second union-find over clusters gives pair groups.

Groups are split 70/15/15 with the greedy method of decision 6, measured in pairs, and stratified by their
duplicate fraction (in tenths), not by a majority label. Groups that mix both labels are then split in proportion
too, and every split keeps the sample's duplicate share. Measured at 0.98:
- 72,447 distinct questions in 69,684 clusters;
- the largest pair group has 193 pairs;
- shares are 70.0/15.0/15.0, with a duplicate share of 36.8% in every split.

Popular questions can join many pairs into one large group. The split step checks:
- each split's pair share is within 2 points of 70/15/15;
- each split's duplicate share is within 2 points of the sample's.

It fails with the size of the largest group if either is missed. Sampling 40,000 of 404,000 pairs, rather than
all of them, also makes such chains less likely.

### 9. Files, manifest and data card

`data/processed/` (gitignored, except `.gitkeep`):
- prepared: `bitext_queries`, `arena_queries`, `arena_chats`, `qqp_pairs`;
- splits:
  - `queries_train`, `queries_validation`, `queries_test`;
  - `replay_test` (all 3,000, with `in_final_replay`);
  - `chats_train`, `chats_validation`, `chats_test`;
  - `qqp_train`, `qqp_validation`, `qqp_test`.

  All are `.parquet`, one file per split, so a later change can be checked to open test files only from
  `make final-eval`;
- `embeddings/`;
- `.steps/`.

`data/splits/manifest.parquet` (committed):
- columns `source` (`bitext`, `arena`, `arena_chat`, `qqp`), `row_id`, `cluster_id`, `split`, and
  `in_final_replay`, so the manifest alone fixes the 1,000-query subset;
- for QQP rows, `cluster_id` is the pair's group (named after its smallest question cluster), the unit kept whole;
- sorted by `source, row_id`;
- written with fixed options (zstd, no dictionary for strings, row group size 65,536), so the same assignment gives
  the same bytes;
- about 150,000 rows, under 3 MB.

`data/README.md` (committed) is written by `card.py` from a template, never by hand. It holds:
- sources with commit and licence;
- the seed and the embedding model;
- the Arena rows dropped for each reason (`not_english`, `unparseable`, `empty`, `too_long`), copied from
  `.steps/prepare.json`, and the chats left out because their first turn was dropped;
- a table of rows per split and source, including replay and `in_final_replay`;
- per-stratum shares;
- the leakage results;
- peak memory and run time per step;
- the cluster-size distribution;
- the near-duplicate threshold and its evidence, recomputed from the data at every build:
  - same-intent Bitext pair counts per cosine band;
  - two seeded sample pairs per band;
  - the reviewer's reading of the bands (decision 5);
- a note on what the scores mean:
  - typo variants just below 0.98 may cross splits;
  - Bitext is templated, so paraphrase-level overlap across splits is expected, and Bitext scores are optimistic;
  - Arena (largest cluster 0.2% of its stratum) is the harder, more honest test;
  - later reports give results per source;
- the SHA-256 fingerprints of decision 10;
- a short "how to use" note, saying test files and the replay set are for `make final-eval` only.

### 10. The committed manifest decides

`split` has two modes, chosen by whether `data/splits/manifest.parquet` exists. No flag overwrites a manifest:
new splits are made only by deleting it, which shows in `git status` and is the reviewer's decision.

**No manifest: build.** It clusters, holds out the replay set, splits, runs the leakage check, and writes the
split files, the manifest and the card (decisions 5 to 9).

**Manifest present: use it.**
1. Read the fingerprints from the committed `data/README.md`. Check the manifest's own SHA-256, and the
   fingerprint of every raw file and prepared dataset. The first mismatch fails with the name and both
   fingerprints.
2. Check that the manifest's `(source, row_id)` set equals the prepared rows, with no row missing or extra.
3. Run the leakage check on the manifest's assignment, using its `cluster_id` and the cached embeddings for the
   cosine.
4. Write the split files from the manifest. The manifest and card are not written; this run's peak memory and
   time go to `.steps/split.json` only, so the committed files stay byte-for-byte the same.

**`--verify-rebuild`.** With a manifest present, this also builds a fresh assignment in memory and compares it,
row by row on `split` and `cluster_id`. Any difference fails with the number of differing rows and the first 10
of them. Neither the manifest, the card nor the split files are changed, because the comparison runs before step
4. The error also prints the embedding fingerprint from the card next to the current one: a differing fingerprint
points to mps or version drift, a matching one points to a code change.

**Fingerprints** (SHA-256, listed in a table in the card):

| Item | Hashed over | Checked when a manifest is present |
|---|---|---|
| Raw files (`bitext-<sha12>.parquet`, `train.csv`, the two QQP Parquet files) | the file's bytes | yes |
| Prepared datasets (`bitext_queries`, `arena_queries`, `arena_chats`, `qqp_pairs`) | a canonical form: rows sorted by id, each row's fields as UTF-8 JSON with sorted keys, one per line | yes |
| Embedding vectors | the float32 vectors in `query_id` order | no; recorded, and shown by `--verify-rebuild` |
| Manifest | the file's bytes | yes |

Prepared datasets are hashed over content, not file bytes, so a newer pyarrow writing different Parquet bytes
does not fail the check. The embedding fingerprint is not enforced, because it is expected to differ on another
machine, and in manifest mode the embeddings do not decide the splits.

Order of writes in build mode: the manifest is written first, so its hash is known, then the card that records
it. Both go to temporary names, and both are renamed only after both are written.

*Alternative:* always recompute and overwrite the manifest. It lost because a different Mac or torch version
could move queries near the 0.98 threshold between splits without anyone noticing, which defeats a held-out set.

### 11. Memory limit

`memory.peak_bytes()` returns the process's peak resident size (`resource.getrusage(RUSAGE_SELF).ru_maxrss`, bytes
on macOS and kilobytes on Linux). On the embed step it adds `torch.mps.driver_allocated_memory()`, because
unified-memory allocations on mps are not all counted as resident.

Each step ends with `check_peak(step, limit)`. It raises `MemoryLimitExceeded(step, limit, peak)` when the peak is
over the limit; the step then exits non-zero and does not write its step file. The limit defaults to 2 GiB and can
be lowered with `--max-memory-mb`, which is how the test makes a step fail.

What keeps each step low:
- Arena is read in chunks;
- vectors are memory-mapped;
- similarity is computed in blocks;
- outputs are written as Parquet row groups.

The 500 MB rule of CLAUDE.md is met, since no input is larger than 184 MB.

### 12. Tests

All tests use synthetic data and fakes. None needs the network, a model, mps or Ollama.

| Scenario | Test (`tests/test_dataset_splits.py` unless noted) |
|---|---|
| Each download records its pinned revision and licence | `test_each_download_records_its_pinned_revision_and_licence` |
| A rerun keeps the pinned revision | `test_a_rerun_keeps_the_pinned_revision` |
| Arena keeps only English first-turn prompts | `test_arena_keeps_only_english_first_turn_prompts` |
| Multi-turn chats keep every turn | `test_multi_turn_chats_keep_every_turn` |
| Bitext keeps every row | `test_bitext_keeps_every_row` |
| The QQP sample is reproducible | `test_the_qqp_sample_is_reproducible` |
| Embeddings are reused, not recomputed | `test_embeddings_are_reused_not_recomputed` |
| A batch size above 32 is refused | `test_a_batch_size_above_32_is_refused` |
| Near-duplicates share a cluster | `test_near_duplicates_share_a_cluster` |
| Cluster ids do not depend on row order | `test_cluster_ids_do_not_depend_on_row_order` |
| Replay set has zero overlap with train/val | `test_replay_set_has_zero_overlap_with_train_val` |
| Replay set has the requested size and final subset | `test_replay_set_has_the_requested_size_and_final_subset` |
| No cluster appears in two splits | `test_no_cluster_appears_in_two_splits` |
| Rerun with the same seed gives identical splits | `test_rerun_with_the_same_seed_gives_identical_splits` |
| Each stratum is split close to 70/15/15 | `test_each_stratum_is_split_close_to_70_15_15` |
| A cluster larger than the validation or test share goes to train | `test_a_cluster_larger_than_the_validation_or_test_share_goes_to_train` |
| A stratum whose largest cluster does not fit in train fails the run | `test_a_stratum_whose_largest_cluster_does_not_fit_in_train_fails_the_run` |
| Split shares are checked before writing | `test_split_shares_are_checked_before_writing` |
| A multi-turn chat follows the split of its first turn | `test_a_multi_turn_chat_follows_the_split_of_its_first_turn` |
| No question cluster spans two QQP splits | `test_no_question_cluster_spans_two_qqp_splits` |
| Data card reports counts per split and the leakage check | `test_data_card_reports_counts_per_split_and_the_leakage_check` |
| A leak fails the run | `test_a_leak_fails_the_run` |
| An existing manifest is used, not recomputed | `test_an_existing_manifest_is_used_not_recomputed` |
| A rebuild that disagrees with the manifest fails | `test_a_rebuild_that_disagrees_with_the_manifest_fails` |
| Changed source data is refused | `test_changed_source_data_is_refused` |
| Manifest matches the prepared splits | `test_manifest_matches_the_prepared_splits` |
| A run over the memory limit fails | `test_a_run_over_the_memory_limit_fails` |

The synthetic set is built from planted vectors: groups of near-copies of random unit vectors, sized so that 3,000
replay queries and the tolerances can be met. It has a few hundred rows per stratum.

**The eval for this change is the real run.** `tests/test_data_splits_committed.py` reads the committed
`data/splits/manifest.parquet` and `data/README.md` (no network, no text) and checks:
- no cluster in two splits;
- replay counts of 2,000, 1,000 and 1,000;
- the balance check of decision 6;
- the card's counts equal the manifest's.

It also recomputes the manifest's SHA-256 and checks it against the fingerprint in the card. It skips with a
reason until the manifest exists.

## Risks / Trade-offs

- **[Resolved] Bitext's templated paraphrases chain into giant clusters at 0.9.**
  → Task 3.5 measured it. 0.9 and the first alternative, average linkage within each intent at 0.9, both failed.
  The reviewer chose 0.98 from band samples (decision 5). The 15% bar was replaced by the train-only rule and the
  balance check of decision 6.
- **[Trade-off] Bitext scores are optimistic.**
  → Rephrasings below 0.98 cross splits by design, and Bitext is templated, so its test questions resemble
  training questions more than real traffic would. The card says so. Arena, with no large clusters, is the harder
  test, and results are reported per source.
- **[Risk] QQP questions chain into one large group.**
  → Sampling 40,000 pairs, plus the 2-point checks in decision 8 with the largest group's size in the error.
- **[Risk] mps vectors differ slightly between machines or torch versions, so recomputed clusters near 0.98 may
  differ.**
  → The manifest decides (decision 10), so a different machine uses it instead of recomputing. `--verify-rebuild`
  shows any drift as an error, never as a silent change. The card records the embedding model, the torch and
  sentence-transformers versions, and the vector fingerprint.
- **[Risk] On another machine, the leakage check's replay cosine, computed from that machine's embeddings, could
  land at 0.98 or more for a manifest that passed where it was built.**
  → It fails, with the pair of ids and the cosine. That pair is a real near-duplicate on that machine, so it is
  reported, not hidden. The fix is a reviewed decision: rebuild by deleting the manifest, or accept it.
- **[Risk] `ru_maxrss` undercounts mps memory.**
  → `torch.mps.driver_allocated_memory()` is added on the embed step. Batch size stays at 32 or less.
- **[Risk] langdetect misclassifies short prompts ("hi", "ok").**
  → Accepted. Such prompts are a small share and are not support queries either way. The `not_english` count is
  in the card.
- **[Trade-off] Response A only in `arena_chats`.** Compression tests need one consistent transcript, not a
  preference pair.
- **[Trade-off] All 3,000 replay queries are held out, but only 1,000 are replayed.** About 2,000 usable queries
  are given up for training, so the final replay fits the M2's 1,000-query limit while the remaining 2,000 stay a
  clean reserve for a larger run in Colab.
- **[Licence] QQP's terms are Quora's ("other" on the hub).** Raw and processed text are not committed or
  redistributed. Only ids go into the committed manifest. The card states each licence.

## Migration Plan

New files only, plus:
- a `.gitignore` entry;
- the `download_bitext.py` rerun rule.

Rollback is deleting `data/processed/*` and the manifest; nothing in the gateway reads them yet. Deleting the
committed manifest is also the only way to make new splits once it exists (decision 10).

## Open Questions

- The exact Arena counts (English share, chats with two or more user turns) are known only after the first run.
  They change the card's numbers, not the design.
