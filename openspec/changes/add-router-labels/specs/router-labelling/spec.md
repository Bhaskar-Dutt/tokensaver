# Spec Delta

## Purpose

Produces the labels the model router learns from: for each query, whether the small model's answer is as good as the
large model's, judged blind on a free Colab GPU and checked before use.

## ADDED Requirements

### Requirement: Query pool
The export SHALL write 2,000 queries to `data/processed/router_pool.parquet`: 1,400 train, 300 validation and 300 test,
each from the split the manifest gives it, two thirds Bitext and one third Arena. No two rows may share a near-duplicate
cluster. Bitext rows MUST be spread over all intents as evenly as their clusters allow, and the same seed MUST give the
same pool.

#### Scenario: The pool has the requested mix
- **GIVEN** the train, validation and test splits and the manifest
- **WHEN** the pool is exported
- **THEN** it holds 933 Bitext and 467 Arena train rows, and 200 Bitext and 100 Arena rows each for validation and test
- **AND** every row's split is the manifest's, and no two rows share a cluster

#### Scenario: An intent with few clusters gives what it has
- **GIVEN** a split in which one intent has 2 usable clusters and every other intent has plenty
- **WHEN** the pool is exported
- **THEN** that intent gives 2 rows, the split still reaches its Bitext total, and the other intents' counts are within one of each other

#### Scenario: The pool export is reproducible
- **GIVEN** the same splits
- **WHEN** the pool is exported twice with one seed and once with another
- **THEN** the first two pools hold the same rows in the same order, and the third differs

### Requirement: The replay set is never used
The export MUST NOT open the replay file, and MUST refuse a row that the manifest lists as replay or does not list.

#### Scenario: The pool never holds a replay query
- **GIVEN** an unreadable replay file, and a split file that holds one query the manifest lists as replay
- **WHEN** the pool is exported
- **THEN** it exits with an error naming that query's id and writes no pool
- **AND** without that query the export succeeds

### Requirement: Prompts match the gateway
Each pool row SHALL hold the messages the gateway would send for that question without a signed-in customer: a
live-classified question carries the no-account-facts instruction just before the user message, and a static one does
not. A question the gateway would answer with a fixed text MUST be left out. Each row records its live decision.

#### Scenario: A live question is labelled with the gateway's instruction
- **GIVEN** a question classified live that names no id, and a static question
- **WHEN** the pool is exported
- **THEN** the messages of each row equal those the provider receives when the gateway gets the same question without customer headers

#### Scenario: Questions the gateway answers itself are left out
- **GIVEN** a split holding "Where is order #88213?"
- **WHEN** the pool is exported
- **THEN** that question is not in the pool, and the export prints how many were left out for this reason

### Requirement: The pool carries the labelling settings
The pool SHALL carry the model tags with their Ollama digests, the Ollama version, the judge and its revision, the
prompts, the generation settings and the seeds, all from settings, config and the local Ollama. The labelling step MUST
take them from the pool and name no model itself.

#### Scenario: Labelling settings travel with the pool
- **GIVEN** `SMALL_MODEL`, `LARGE_MODEL` and `JUDGE_MODEL` set to three test names, and an Ollama that lists digests for the first two
- **WHEN** the pool is exported and labelled with fake models
- **THEN** the labelling step asks for exactly those three names, and the results record them with both digests

#### Scenario: A model that is not pulled stops the export
- **GIVEN** a local Ollama that does not list `SMALL_MODEL`
- **WHEN** the pool is exported
- **THEN** it exits with an error naming the model and writes no pool

### Requirement: Answers come from the gateway's own models
Both answers SHALL come from Ollama running the pool's model tags. Before generating, the labelling step MUST compare
the digest of each pulled model with the pool's, and stop when they differ.

#### Scenario: A different model digest stops labelling
- **GIVEN** a pool that records digest `a80c` for the large model, and a Colab Ollama whose pulled model has digest `b91d`
- **WHEN** labelling starts
- **THEN** it stops before generating anything, with an error naming the model and both digests

### Requirement: Blind judging in both orders
The judge SHALL see the full prompt and both answers as "A" and "B", and MUST NOT see which model wrote which. Every pair
is judged twice, the second time with the answers swapped; which order comes first is drawn from the recorded seed. Each
verdict is A, B or tie. Any other reply MUST be stored as invalid.

#### Scenario: The judge never learns which model answered
- **GIVEN** a row with a small and a large answer
- **WHEN** both judge prompts are built
- **THEN** each holds the row's messages, any instruction included, and both answers, and no model name, size or route
- **AND** the two prompts differ only in which answer is A and which is B

#### Scenario: The answer order is random and reproducible
- **GIVEN** 2,000 queries and a seed
- **WHEN** the first orders are drawn twice with that seed
- **THEN** both draws are equal, and the small answer comes first in 45% to 55% of the rows

### Requirement: Labels are derived at import
Each verdict names a winner: small, large or tie. The import SHALL derive the label from the two raw verdicts and the
answer order: 0 when either verdict names large, 1 when neither does. A row with an invalid verdict has no label. The
labelling step MUST save both raw verdicts and derive no label, so that a changed rule needs no new labelling run.

#### Scenario: Small is as good when no verdict prefers large
- **GIVEN** pairs whose two verdicts name small twice, small and tie, and tie twice
- **WHEN** the labels are derived
- **THEN** all three are 1

#### Scenario: Any verdict for large means small is not as good
- **GIVEN** pairs whose two verdicts name large twice, large and tie, and large and small
- **WHEN** the labels are derived
- **THEN** all three are 0

#### Scenario: An invalid verdict gives no label
- **GIVEN** a pair whose verdicts are "A" and "both are fine"
- **WHEN** the label is derived
- **THEN** the row is marked invalid and has no label

#### Scenario: Both raw verdicts are saved and no label
- **GIVEN** a pair whose judge replies are "A" and "both are fine"
- **WHEN** the results file is read
- **THEN** it holds both replies as given and which answer was A first, and no label or winner

#### Scenario: Labels are derived at import from the raw verdicts
- **GIVEN** results that hold raw verdicts and an outdated label column
- **WHEN** they are imported
- **THEN** every label follows from the row's two verdicts and its order, and the outdated column is ignored

### Requirement: Every response is checkpointed and never repeated
The labelling step SHALL save every response to durable storage at least every 200 responses, keyed by a hash of the
model, its digest or revision, the prompt and the parameters. It MUST look each response up by that key first and
generate only what is missing.

#### Scenario: An interrupted run loses at most 200 rows
- **GIVEN** a labelling run stopped after 450 small-model answers
- **WHEN** it is started again
- **THEN** it generates the small-model answers from row 401 on, and no earlier one
- **AND** the results equal those of an uninterrupted run

#### Scenario: A half-written checkpoint is ignored
- **GIVEN** a checkpoint folder in which the last file was cut off while being written
- **WHEN** the run is started again
- **THEN** those responses are generated again, and the results are complete

#### Scenario: A changed prompt is generated again
- **GIVEN** a finished run, and a new pool in which 10 rows have a changed prompt
- **WHEN** labelling runs on the new pool with the same checkpoint folder
- **THEN** it generates answers for those 10 rows only

### Requirement: Results file
The results SHALL be one Parquet file with one row per pool query: both answers with Ollama's exact input and output
token counts, the first order, both raw verdicts and the seeds. Its metadata MUST hold the model names, both
Ollama digests, the Ollama version, the judge's revision and the pool's fingerprint.

#### Scenario: The results hold answers, raw verdicts, seeds and digests
- **GIVEN** a pool labelled with fake models
- **WHEN** the results file is read
- **THEN** it has every pool query once, with both answers, four token counts, the first order, both raw verdicts and the seeds
- **AND** its metadata names the three models, both Ollama digests, the judge's revision and the pool's fingerprint

### Requirement: Validated import
The import SHALL check the results before storing labels: columns and types, that the queries and fingerprint are the
pool's, that models and digests match the pool and settings, that each answer and verdict equals its saved response,
and that at most 5% of rows are invalid. A failure MUST name the check and change no file. Invalid rows are left out and
counted.

#### Scenario: Valid results are imported
- **GIVEN** results that match the pool, with 14 invalid train rows and none elsewhere
- **WHEN** they are imported
- **THEN** the train and validation labels file holds 1,686 rows and the test labels file 300, each row with its split, source, live decision, token counts and label
- **AND** both files' metadata holds the two Ollama digests

#### Scenario: Results that fail validation are refused
- **GIVEN** results with, in turn, a missing column, a wrong type, a missing query, an unknown query, another pool's fingerprint, another judge, another digest, an answer that differs from its saved response, and 6% invalid rows
- **WHEN** each is imported
- **THEN** each import exits with an error naming the failed check, and existing labels files are unchanged

### Requirement: Imported responses are cached
The import SHALL store every answer and verdict in `data/llm_cache/router/` under its key, so that no later step
generates it again.

#### Scenario: Imported responses are in the response cache
- **GIVEN** valid results for a pool
- **WHEN** they are imported twice
- **THEN** every answer and both verdicts of every pair are found by key and stored once

### Requirement: Test labels stay sealed
Test labels SHALL be stored only in `data/processed/router_labels_test.parquet`, and nothing in this capability may
evaluate on them. The notebook, the import, the label report and the reviewer's sheet MUST NOT print, summarise or show
a test label, verdict or answer.

#### Scenario: No output reveals a test label
- **GIVEN** two result sets that differ only in their test rows' verdicts and labels
- **WHEN** each is labelled, imported and reported
- **THEN** the printed output, the report and the reviewer's sheet are identical for both
- **AND** the train and validation labels file holds no test row

### Requirement: Label report
The report SHALL give, for train and validation rows, the share of label 1 by split, source and live decision, the
invalid count, the share of pairs whose two verdicts name different winners as the position-bias figure, and the judge's agreement with
the reviewer. It MUST name the judge, both model tags and their digests.

#### Scenario: The report describes the labels
- **GIVEN** imported labels
- **WHEN** the report is written
- **THEN** it holds each of those figures with the number of rows behind it, and names the judge, the model tags and their digests

#### Scenario: A judge that always picks A is reported as fully biased
- **GIVEN** labels from a fake judge that always answers A
- **WHEN** the report is written
- **THEN** the disagreement rate is 100%, and every label is 0

### Requirement: Judge-vs-human agreement
The import SHALL write a sheet of 50 seeded train or validation rows, never test, with the prompt and both answers in blind order, without the
judge's verdict. The report MUST give the agreement with the reviewer's verdicts, or say it is pending. No tool may
write a verdict or overwrite a sheet that holds one.

#### Scenario: The sheet holds no test row
- **GIVEN** imported labels for all three splits
- **WHEN** the sheet is written
- **THEN** its 50 rows are all train or validation rows, and it shows neither a verdict nor a model name

#### Scenario: Agreement with the reviewer is reported
- **GIVEN** a sheet whose 50 verdicts give the judge's label in 40 rows
- **WHEN** the report is written
- **THEN** it gives an agreement of 80% over 50 rows, and Cohen's kappa

#### Scenario: Missing human verdicts are reported as pending
- **GIVEN** a sheet with 10 of 50 verdicts filled in
- **WHEN** the report is written
- **THEN** it says that agreement is pending with 10 of 50 done, and gives no agreement figure

#### Scenario: A sheet with human verdicts is never overwritten
- **GIVEN** a sheet holding one human verdict
- **WHEN** labels are imported again
- **THEN** the sheet is unchanged
