# Spec Delta: dataset-splits

## Purpose

The datasets every tuning and evaluation step uses (Bitext, Arena and QQP), prepared at pinned revisions and split
by near-duplicate cluster so that nothing tuned on one split leaks into another, with a replay set held out from
all of them.

## ADDED Requirements

### Requirement: Pinned dataset downloads
Each source (Bitext, `lmarena-ai/arena-human-preference-55k` and GLUE QQP) SHALL be downloaded at a pinned
commit into `data/raw/<source>/`, which is not committed. Each download MUST write a `REVISION` file with the
dataset id, the full commit hash, the row count and the licence from the dataset card, and a later run MUST
reuse that commit instead of the newest one.

#### Scenario: Each download records its pinned revision and licence
- **GIVEN** a dataset hub that reports commit `c1` and licence `apache-2.0` for a dataset
- **WHEN** the download runs for that dataset
- **THEN** it fetches the files at commit `c1` and writes a `REVISION` file naming the dataset, `c1`, the row count and `apache-2.0`

#### Scenario: A rerun keeps the pinned revision
- **GIVEN** a `REVISION` file recording commit `c1` and a hub whose newest commit is now `c2`
- **WHEN** the download runs again without asking for a new revision
- **THEN** it fetches commit `c1`, and `REVISION` still records `c1`

### Requirement: Prepared datasets
The prepared data SHALL be Parquet in `data/processed/`: every Bitext row; the first user turn of each English
Arena conversation, leaving out turns that are empty, unparseable or over 2,000 characters; every English Arena
conversation with two or more user turns, all turns kept; and a seeded sample of 40,000 labelled QQP pairs from
GLUE train and validation. Rows left out MUST be counted by reason.

#### Scenario: Arena keeps only English first-turn prompts
- **GIVEN** Arena rows with an English two-turn conversation, a French conversation, a prompt that is not valid JSON, an empty first turn and an English first turn of 2,500 characters
- **WHEN** the Arena queries are prepared
- **THEN** only the first turn of the English two-turn conversation is kept
- **AND** the left-out rows are counted under the reasons not English, unparseable, empty and too long

#### Scenario: Multi-turn chats keep every turn
- **GIVEN** an English Arena conversation with three user turns and their responses, and an English one-turn conversation
- **WHEN** the multi-turn chats are prepared
- **THEN** the three-turn conversation is kept with all three user turns and responses in order, and the one-turn conversation is not

#### Scenario: Bitext keeps every row
- **GIVEN** the Bitext rows at the pinned revision
- **WHEN** the Bitext queries are prepared
- **THEN** there is one query per row, with its instruction, intent and category

#### Scenario: The QQP sample is reproducible
- **GIVEN** the QQP train and validation pairs and a seed
- **WHEN** the sample is drawn twice with that seed
- **THEN** both draws hold the same 40,000 pairs, and a different seed gives a different sample

### Requirement: Query embeddings
Queries SHALL be embedded with the model named by `EMBEDDING_MODEL` on `EMBEDDING_DEVICE`, falling back to the
CPU when that device is unavailable, in batches of at most 32. Embeddings MUST be cached on disk by model and
text, so a rerun reads the cached vectors instead of embedding again. A batch size above 32 MUST be refused.

#### Scenario: Embeddings are reused, not recomputed
- **GIVEN** queries that were embedded once with a model
- **WHEN** the embedding step runs again with the same model and the same queries
- **THEN** no query is embedded again, and the vectors read back equal the cached ones

#### Scenario: A batch size above 32 is refused
- **GIVEN** `EMBEDDING_BATCH_SIZE` set to 64
- **WHEN** the embedding step starts
- **THEN** it exits with an error naming `EMBEDDING_BATCH_SIZE` and the limit of 32, and embeds nothing

### Requirement: Near-duplicate clusters
Queries whose embeddings have a cosine similarity of 0.98 or more SHALL be in the same cluster, transitively, and
a query with no such neighbour MUST be a cluster of its own. A cluster's id MUST be the smallest query id among its
members, so it does not depend on the order of the rows. Bitext and Arena queries MUST be clustered together.

#### Scenario: Near-duplicates share a cluster
- **GIVEN** queries a, b, c and d where a–b and b–c have cosine 0.99, a–c has 0.97, and d has below 0.98 with each of them
- **WHEN** the queries are clustered
- **THEN** a, b and c share one cluster, and d is a cluster of its own

#### Scenario: Cluster ids do not depend on row order
- **GIVEN** the same queries in two different orders
- **WHEN** each order is clustered
- **THEN** every query gets the same cluster id in both, equal to the smallest query id in its cluster

### Requirement: Replay holdout
Before splitting, the replay set SHALL take 3,000 queries as whole clusters: 2,000 Bitext, in proportion to each
intent's share, and 1,000 Arena, written to `data/processed/replay_test.parquet`. A seeded subset of 1,000 (667
Bitext, 333 Arena) MUST be marked `in_final_replay`. Queries of a replay cluster MUST NOT appear in any other split.

#### Scenario: Replay set has zero overlap with train/val
- **GIVEN** the replay set and the train and validation splits
- **WHEN** they are compared
- **THEN** they share no query id, no cluster and no normalized query text
- **AND** no replay query has a cosine of 0.98 or more with any train or validation query, and the same holds for the test split

#### Scenario: Replay set has the requested size and final subset
- **GIVEN** prepared Bitext and Arena queries and a seed
- **WHEN** the replay set is drawn
- **THEN** it holds exactly 2,000 Bitext and 1,000 Arena queries, each Bitext intent within one query of its proportional share
- **AND** exactly 667 Bitext and 333 Arena queries are marked `in_final_replay`, the same ones for the same seed

### Requirement: Grouped stratified splits
Queries outside the replay set SHALL be split 70/15/15 into train, validation and test, every cluster whole,
stratified by Bitext intent (Arena one stratum), each query counted in its own stratum. A cluster over 15% of its
stratum MUST go to train. Same inputs, embeddings and seed MUST give identical splits. A chat MUST take its first
turn's split, and is left out when that turn is in the replay set.

#### Scenario: No cluster appears in two splits
- **GIVEN** the train, validation, test and replay splits
- **WHEN** the cluster of every query is looked up
- **THEN** each cluster appears in exactly one split

#### Scenario: Rerun with the same seed gives identical splits
- **GIVEN** the same prepared queries, the same cached embeddings, the same seed and no committed manifest
- **WHEN** the splits are built twice
- **THEN** both runs assign every query to the same split and write byte-identical manifests

#### Scenario: Each stratum is split close to 70/15/15
- **GIVEN** prepared queries in several strata, each cluster at most 15% of its stratum
- **WHEN** the splits are built
- **THEN** each stratum's train, validation and test shares are each within 2 percentage points of 70, 15 and 15

#### Scenario: A cluster larger than the validation or test share goes to train
- **GIVEN** a stratum in which one cluster holds 40% of the queries
- **WHEN** the splits are built
- **THEN** that cluster is in train, and the stratum's validation and test shares are each at least 10%

#### Scenario: A stratum whose largest cluster does not fit in train fails the run
- **GIVEN** a stratum in which one cluster holds 80% of the queries
- **WHEN** the splits are built
- **THEN** the run exits with an error naming the stratum and its largest cluster's share, and writes no manifest

#### Scenario: A multi-turn chat follows the split of its first turn
- **GIVEN** multi-turn chats whose first turns are in train, test and the replay set
- **WHEN** the chats are assigned to splits
- **THEN** the first two get train and test, and the third is left out

### Requirement: Split balance check
Before anything is written, every stratum's largest cluster SHALL fit in train (at most 70% of the stratum), and
validation and test MUST each hold at least 10% of every stratum; a stratum whose clusters are all at most 15% of
it MUST be within 2 points of 70/15/15. Any miss MUST fail the run with the stratum and its shares.

#### Scenario: Split shares are checked before writing
- **GIVEN** an assignment in which one stratum's test share is 8%
- **WHEN** the balance check runs
- **THEN** it exits with an error naming that stratum and its train, validation and test shares

### Requirement: QQP pair splits
The QQP pairs SHALL be split into train, validation and test (70/15/15), kept apart from the query splits, so that
no question cluster (cosine of 0.98 or more, as for queries) spans two splits, stratified by the duplicate label. The
duplicate share of each split MUST be within 2 percentage points of the sample's.

#### Scenario: No question cluster spans two QQP splits
- **GIVEN** QQP pairs whose questions share clusters across pairs
- **WHEN** the pairs are split
- **THEN** every question cluster appears in exactly one split, and each split's duplicate share is within 2 points of the whole sample's

### Requirement: Leakage check and data card
A leakage check SHALL count clusters in more than one split, replay queries found in another split and the highest
replay-to-train-or-validation cosine, which MUST be below 0.98 (allowing a float rounding margin of 1e-5); any leak MUST fail the run and write nothing. A clean
run MUST write `data/README.md` with counts per split and source, revisions, licences, seed, drops, the check,
peak memory, fingerprints, and the threshold's evidence.

#### Scenario: Data card reports counts per split and the leakage check
- **GIVEN** a clean run of the pipeline
- **WHEN** `data/README.md` is read
- **THEN** it lists each source's revision and licence, the row counts per split and per source including the replay set and its `in_final_replay` subset, the seed, the peak memory, and a leakage check with zero shared clusters, zero replay overlap and the highest replay cosine
- **AND** it lists the Arena prompts dropped for each reason (not English, unparseable, empty, too long), each count equal to the prepare step's
- **AND** it lists a SHA-256 fingerprint for every raw file, every prepared dataset, the embedding vectors and the manifest
- **AND** it states the 0.98 threshold with the evidence for it (same-intent pair counts and sample pairs per cosine band), that typo variants just below 0.98 may cross splits, that Bitext is templated so paraphrase-level overlap across splits is expected and its scores are optimistic, and that Arena is the harder test

#### Scenario: A leak fails the run
- **GIVEN** splits in which one cluster appears in both train and test
- **WHEN** the leakage check runs
- **THEN** it exits with an error naming the cluster and the two splits, and writes no manifest and no data card

### Requirement: Committed manifest is the record of the splits
`data/splits/manifest.parquet` (source, row id, cluster id, split, in final replay) SHALL be the record of the splits. When it
exists, the split step MUST take every assignment from it and MUST NOT write a new one; new splits are computed only
when no manifest exists. Prepared data or a manifest whose fingerprint differs from the data card, or a rebuild that
disagrees with the manifest, MUST fail without changing any file.

#### Scenario: An existing manifest is used, not recomputed
- **GIVEN** a committed manifest and data card, and prepared data whose fingerprints match the card
- **WHEN** the split step runs
- **THEN** every split file follows the manifest's split for each row
- **AND** the manifest and the data card are byte-for-byte unchanged

#### Scenario: A rebuild that disagrees with the manifest fails
- **GIVEN** a committed manifest, and cached embeddings that now put one query in a different cluster
- **WHEN** the split step rebuilds the splits and compares them with the manifest
- **THEN** it exits with an error giving the number of rows whose split or cluster differs and the first of them
- **AND** the manifest, the data card and the split files are unchanged

#### Scenario: Changed source data is refused
- **GIVEN** a committed manifest, and a data card whose fingerprint for the Arena queries differs from the prepared Arena queries
- **WHEN** the split step runs
- **THEN** it exits with an error naming the Arena queries and both fingerprints, and changes no file
- **AND** a manifest edited after its data card was written is refused the same way, naming the manifest

#### Scenario: Manifest matches the prepared splits
- **GIVEN** a clean run
- **WHEN** the manifest is compared with the split Parquet files
- **THEN** every row of every split file appears once in the manifest with the same split and cluster, and the manifest holds no other rows

### Requirement: Memory limit
Every step of the pipeline SHALL keep its peak memory under 2 GB. Each step MUST measure its own peak memory,
record it for the data card, and exit with an error naming the step and the measured peak when it exceeds the
limit.

#### Scenario: A run over the memory limit fails
- **GIVEN** a pipeline step run with a memory limit lower than its measured peak
- **WHEN** the step finishes
- **THEN** it exits with an error naming the step, the limit and the measured peak, and its output is not recorded as complete
