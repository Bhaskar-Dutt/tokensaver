# Tasks: add-datasets-and-splits

## 1. Dependencies, settings and memory guard

- [x] 1.1 Add `sentence-transformers` and `langdetect` to the `dev` group (`uv add --dev ...`). Check:
  `uv run python -c "import sentence_transformers, langdetect, torch; print(torch.backends.mps.is_available())"`
  prints `True`; `uv tree --no-dev` shows the runtime dependencies unchanged. Add `langdetect`,
  `sentence_transformers` and `torch` to the mypy override for untyped dev-only modules (only if mypy needs it).
- [x] 1.2 Write `src/tokensaver/data/settings.py` with `DataSettings`: `EMBEDDING_MODEL` (required),
  `EMBEDDING_DEVICE` (default `mps`), `EMBEDDING_BATCH_SIZE` (default 32, 1 to 32). This is design decision 4.
  An out-of-range value raises an error naming the variable and the limit. Add
  `test_a_batch_size_above_32_is_refused` and check that it passes.
- [x] 1.3 Write `src/tokensaver/data/memory.py` with `peak_bytes()`, `check_peak(step, limit)` and
  `MemoryLimitExceeded`, plus the step-file writer that only writes after the check passes (decisions 1 and 11).
  Add `test_a_run_over_the_memory_limit_fails`: a step run with `--max-memory-mb 1` exits non-zero with the
  step, limit and peak in the message, and writes no step file. Check that it passes.
- [x] 1.4 Change `.gitignore` to ignore `data/processed/*` except `data/processed/.gitkeep`. Check that
  `git check-ignore data/processed/x.parquet` matches, `git check-ignore data/splits/manifest.parquet` and
  `git check-ignore data/README.md` do not, and `.gitkeep` is still tracked.

## 2. Pinned downloads

- [x] 2.1 Move the revision record and the "reuse the commit in `REVISION` unless `--revision` is given" rule into
  one helper shared by `scripts/download_bitext.py` and `scripts/download_datasets.py` (decision 2). Keep Bitext's
  `REVISION` format. Add these tests (with `HfApi` and `hf_hub_download` mocked) and check they pass:
  - `test_each_download_records_its_pinned_revision_and_licence`
  - `test_a_rerun_keeps_the_pinned_revision`

  Then run `make data-bitext` and check that `data/raw/bitext/REVISION` still names
  `430d1a89bd93bd1fa23c16f29dd53e73f0087443`.
- [x] 2.2 Write `scripts/download_datasets.py arena|qqp`. It downloads Arena's `train.csv` and the QQP train and
  validation Parquet files at the current commit into `data/raw/arena/` and `data/raw/qqp/`, with a `REVISION`
  file each. Run both and check:
  - Arena records `18c29834…` (or report the new commit before going on), `apache-2.0`, and its row count;
  - QQP records `bcdcba79…`, licence `other`, and 363,846 + 40,430 rows;
  - `git status` shows nothing under `data/raw/`.

## 3. Prepare, embed and cluster

- [x] 3.1 Write `src/tokensaver/data/sources.py` for Bitext rows and Arena queries and chats: Arena is read in
  chunks of 5,000 with `langdetect` seeded, drops are counted by reason, and ids follow decision 3. Add these
  tests and check they pass:
  - `test_bitext_keeps_every_row`
  - `test_arena_keeps_only_english_first_turn_prompts`
  - `test_multi_turn_chats_keep_every_turn`
- [x] 3.2 Add the seeded 40,000-pair QQP sample from pooled train and validation (decision 8). Add
  `test_the_qqp_sample_is_reproducible` and check that it passes.
- [x] 3.3 Write `scripts/prepare_datasets.py prepare` and run it on the real downloads. Check:
  - `bitext_queries.parquet` has 26,872 rows;
  - the Arena drop counts for each reason (not English, unparseable, empty, too long) and the number of chats
    are recorded in `.steps/prepare.json`;
  - `qqp_pairs.parquet` has 40,000 rows;
  - the recorded peak is under 2 GiB.

  Report the counts.
- [x] 3.4 Write `src/tokensaver/data/embed.py`, with the cache of decision 4 (`vectors.f32` + `index.parquet`,
  keyed by SHA-256 of the text, normalised float32), and the `embed` subcommand. Add
  `test_embeddings_are_reused_not_recomputed` with a fake encoder that counts calls, and check that it passes.
  Run `embed` on the real data. Record in `.steps/embed.json`:
  - the device actually used;
  - texts embedded;
  - wall time;
  - the peak, including mps memory, which must be under 2 GiB.

  Run it a second time and check that it embeds 0 texts.
- [x] 3.5 Write `src/tokensaver/data/cluster.py`: blocked similarity, union-find, and the cluster id as the
  smallest `query_id` (decision 5). Add these tests and check they pass:
  - `test_near_duplicates_share_a_cluster`
  - `test_cluster_ids_do_not_depend_on_row_order`

  **Checkpoint:** cluster the real Bitext and Arena queries and report the cluster-size distribution: per intent,
  the largest cluster as a share of that intent, and the number of clusters. If any intent's largest cluster
  holds more than 15% of its rows, stop here. Do not change `cluster.py` or the spec. Instead, in a scratch
  script, measure average-linkage clustering within each Bitext intent at the same 0.9 threshold (design,
  Risks), and show both sets of numbers:
  - the largest-cluster share and cluster count per intent;
  - the size distribution;
  - the pairs above 0.9 split across clusters.

  Propose average linkage as the first alternative, and wait for the user's decision before the spec is revised.
  Otherwise go on.

  *Outcome:* 0.9 and average linkage both failed. The reviewer chose 0.98 from same-intent band samples. The
  spec now uses 0.98 for clustering and leakage, and the train-only rule with a balance check replaces the 15% bar.
  Set `THRESHOLD = 0.98` (0.98 or more links), update the cluster scenario test, and check that at 0.98 every
  intent's largest cluster fits in train and validation and test keep at least 10%.

## 4. Replay, splits, leakage check and outputs

- [x] 4.1 Write the replay holdout and the `in_final_replay` subset in `src/tokensaver/data/splits.py`
  (decision 6): largest-remainder quotas, whole single-source clusters, a seeded order, and an error when a quota
  cannot be filled exactly. Add `test_replay_set_has_the_requested_size_and_final_subset` and check that it
  passes.
- [x] 4.2 Write the grouped stratified 70/15/15 split (one pass over all clusters, each member counted in its own
  stratum, clusters over 15% to train), its balance check, and the chat assignment (decision 6). Add these tests and check they pass:
  - `test_no_cluster_appears_in_two_splits`
  - `test_each_stratum_is_split_close_to_70_15_15`
  - `test_a_cluster_larger_than_the_validation_or_test_share_goes_to_train`
  - `test_a_stratum_whose_largest_cluster_does_not_fit_in_train_fails_the_run`
  - `test_split_shares_are_checked_before_writing`
  - `test_a_multi_turn_chat_follows_the_split_of_its_first_turn`
- [x] 4.3 Write the QQP pair split: question clusters, pair groups, splitting per label, and the 2-point checks
  (decision 8). Add `test_no_question_cluster_spans_two_qqp_splits` and check that it passes.
- [x] 4.4 Write `src/tokensaver/data/leakage.py`. It checks for shared clusters, replay ids and normalised texts
  found in other splits, and the highest replay-to-train/validation and replay-to-test cosine (decision 7). It
  raises before any output is opened. Add these tests and check they pass:
  - `test_replay_set_has_zero_overlap_with_train_val`
  - `test_a_leak_fails_the_run`, which also checks that no manifest or card was written.
- [x] 4.5 Write the `split` subcommand's build mode (no manifest yet) and `src/tokensaver/data/card.py`:
  - the split Parquet files, `data/splits/manifest.parquet` with fixed write options, and `data/README.md` with
    the SHA-256 fingerprint table (decisions 9 and 10);
  - everything written to temporary names and renamed into place;
  - the step files' input hashes checked first.

  Add these tests and check they pass:
  - `test_manifest_matches_the_prepared_splits`
  - `test_data_card_reports_counts_per_split_and_the_leakage_check`
  - `test_rerun_with_the_same_seed_gives_identical_splits`, which checks byte-identical manifests and that a
    different seed changes the assignment.
- [x] 4.6 Write the manifest mode and `--verify-rebuild` (decision 10):
  - with a manifest present, check the card's fingerprints and the manifest's row set, run the leakage check on
    the manifest's assignment, and write split files from it, never the manifest or the card;
  - `--verify-rebuild` compares a fresh build row by row and fails on any difference;
  - no option overwrites an existing manifest.

  Add these tests and check they pass:
  - `test_an_existing_manifest_is_used_not_recomputed`, which also checks the manifest and card bytes are
    unchanged;
  - `test_a_rebuild_that_disagrees_with_the_manifest_fails`, which also checks no file changed;
  - `test_changed_source_data_is_refused`, for a changed prepared dataset and for an edited manifest.

## 5. Real run and committed record

- [x] 5.1 Add `make data`: download Arena and QQP, then `prepare`, `embed` and `split`, each as its own process;
  the seed is passed through as `SEED ?= 42`. Run `make data` end to end. Check that:
  - it exits 0;
  - `data/README.md` states the threshold evidence and the Bitext/Arena note, and shows zero shared clusters, zero replay overlap, the highest replay cosine below 0.98,
    2,000 + 1,000 replay queries with 667 + 333 in the final subset, and every step's peak under 2 GiB;
  - the balance check passes.

  Report the counts per split.
- [x] 5.2 With the manifest now present, run `uv run python scripts/prepare_datasets.py split` and then
  `... split --verify-rebuild`. Check that both exit 0, and with `cmp` against copies taken before that the
  manifest and `data/README.md` are byte-identical. Check that `.steps/split.json` records the manifest mode.
- [x] 5.3 Write `tests/test_data_splits_committed.py` (decision 12). It runs on the committed manifest and card,
  with no network or text, and skips with a reason until the manifest exists. Check that it passes. Check that
  `git status --short data/` lists only `data/README.md` and `data/splits/manifest.parquet`, and that the
  manifest is under 5 MB.

## 6. Done

- [x] 6.1 Tests pass: `make test`.
- [x] 6.2 `make lint` passes.
- [x] 6.3 The evals for this change pass: the leakage check in `make data` reports no leak, and
  `uv run pytest tests/test_data_splits_committed.py` passes without skipping.
- [x] 6.4 Docs updated:
  - README: a "Datasets" section covering sources and licences, `make data`, the split files, the replay set and
    its `in_final_replay` subset, and the rule that test files are for `make final-eval` only;
  - CLAUDE.md:
    - add `make data` to Commands;
    - the replay line says 3,000 queries are held out and `make final-eval` replays the 1,000-query
      `in_final_replay` subset;
    - the "cosine > 0.9" data-hygiene rule becomes "cosine ≥ 0.98" (chosen from band samples; see
      `data/README.md`), for both clustering and the leakage check;
    - `data/splits/manifest.parquet` is the record of the splits: never delete or regenerate it without the
      reviewer's approval, and treat a fingerprint or rebuild mismatch as an error to report, not to work
      around;
  - `.env.example`: add `EMBEDDING_BATCH_SIZE=32`.

## Workflow follow-up

- The user reviews `data/README.md` and commits it with `data/splits/manifest.parquet` (and the rest of the
  change) when they choose.
- Archive with `openspec-archive-change add-datasets-and-splits` after verify.
