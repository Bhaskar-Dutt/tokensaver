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

### Requirement: A trial sees the pool's own mix
The pool SHALL be written in a seeded order in which every split and source is spread evenly, so that the first N rows
of a trial hold about the same shares as the whole pool. The order MUST follow from the seed alone.

#### Scenario: A trial sees the pool's own mix
- **GIVEN** a pool of 2,000 rows, two thirds of them from one source
- **WHEN** the first 120 rows are taken as a trial
- **THEN** each split and source is within a few points of its share of the whole pool, and a second export gives the same order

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
answer order: 0 only when both verdicts name large, else 1. Two verdicts that differ are a pair the judge cannot
separate, which counts as a tie. A row with an invalid verdict has no label. The labelling step MUST save both raw
verdicts and derive no label, so that a changed rule needs no new labelling run.

#### Scenario: Small is not as good only when both verdicts prefer large
- **GIVEN** a pair whose two verdicts both name large
- **WHEN** the label is derived
- **THEN** it is 0

#### Scenario: Agreeing verdicts for small or tie mean small is as good
- **GIVEN** pairs whose two verdicts name small twice, tie twice, and small and tie
- **WHEN** the labels are derived
- **THEN** all three are 1

#### Scenario: Verdicts that differ count as a tie
- **GIVEN** pairs whose two verdicts name small and large, large and small, and large and tie
- **WHEN** the labels are derived
- **THEN** all three are 1, and each is counted as a pair whose verdicts differ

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

### Requirement: Judge prompts are compared on the same answers
The config holds every judge prompt by name and names the one in use, and the pool carries them all. The labelling step
SHALL judge with another named prompt on request, reusing the saved answers, so two prompts can be compared without
generating an answer again. Judging with a prompt the pool does not hold MUST stop the run.

#### Scenario: Another judge prompt reuses the saved answers
- **GIVEN** a pool labelled with the prompt it names
- **WHEN** it is labelled again with the pool's other prompt
- **THEN** no answer is generated again, both pairs of verdicts are saved apart, and each results file names the prompt that made it

#### Scenario: An unknown judge prompt stops the run
- **GIVEN** a pool holding the prompts `v1` and `v2`
- **WHEN** labelling is asked for prompt `v3`
- **THEN** it stops with an error naming `v3` and the prompts the pool holds, and generates nothing

### Requirement: Trust gate for judge prompts
A judge prompt is usable only if, on the 120-row trial, at most 25% of its rows are inconsistent and its label agrees
with at least 70% of the reviewer's 30 verdicts. A row is inconsistent when its two verdicts name different winners or
one is invalid; a row without a label does not agree. Only train and validation rows SHALL count.

#### Scenario: A prompt within both limits is usable
- **GIVEN** 100 trial rows and 30 verdicts of the reviewer
- **WHEN** prompts with 25 inconsistent rows and 21 agreements, 26 and 30, and 0 and 20 are checked
- **THEN** only the first is usable

#### Scenario: An invalid verdict counts against the prompt
- **GIVEN** a row whose two verdicts are both invalid, and which the reviewer judged
- **WHEN** the prompt is scored
- **THEN** the row counts as inconsistent and as a disagreement

#### Scenario: The trial is scored without its test rows
- **GIVEN** a 120-row trial with 18 test rows
- **WHEN** it is scored
- **THEN** every prompt's figures are over the other 102 rows

### Requirement: The judge prompt is chosen by the gate
The scoring SHALL record every prompt's counts with a fingerprint of its judge settings, and choose the usable prompt
with the higher agreement; between equals, the more consistent one. If no prompt is usable it MUST choose none and exit
with an error.

#### Scenario: The usable prompt with higher agreement is chosen
- **GIVEN** a usable prompt with 22 of 30 agreements, and another prompt with more
- **WHEN** the prompt is chosen
- **THEN** it is the other one if that is usable, else the first
- **AND** between two usable prompts with equal agreement it is the more consistent one

#### Scenario: No usable prompt stops the change
- **GIVEN** one prompt that always picks the first answer, and one that never agrees with the reviewer
- **WHEN** the trial is scored
- **THEN** both prompts' figures are reported, none is chosen, and the command exits with an error that says not to start the full run

#### Scenario: An unfinished trial sheet passes no prompt
- **GIVEN** a trial sheet with 29 of 30 verdicts
- **WHEN** the trial is scored
- **THEN** it exits with an error and records nothing

### Requirement: Only a usable prompt's labels are imported
The import MUST refuse labels whose judge settings are not recorded as usable, and change no file.

#### Scenario: Labels of a prompt that has not passed are refused
- **GIVEN** no trial record, or one in which the labels' prompt failed a limit, is missing, or had another text
- **WHEN** the labels are imported
- **THEN** the import exits with an error naming the trust gate and the prompt, and writes no labels and no sheet

### Requirement: One model on the GPU at a time
The judge runs on the same free GPU as the answering models. The labelling step SHALL wait until Ollama has unloaded
every model before it loads the judge, and SHALL load the judge once for both passes. A model still loaded after the
wait MUST stop the run rather than risk running out of memory.

#### Scenario: The judge is loaded once for both passes
- **GIVEN** a run that judges every pair in both orders
- **WHEN** it finishes
- **THEN** the judge was loaded once

#### Scenario: Ollama is unloaded before the judge
- **GIVEN** Ollama holding an answering model
- **WHEN** the judge is about to be loaded
- **THEN** the run asks Ollama to unload it and waits until nothing is loaded

#### Scenario: A model that stays loaded stops the run
- **GIVEN** Ollama still reporting a loaded model after the wait
- **WHEN** the judge is about to be loaded
- **THEN** the run stops with an error and loads no judge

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
invalid count, the share of pairs whose two verdicts name different winners as the position-bias figure (all of them label 1), and the
judge's agreement with the reviewer. It MUST name the judge, both model tags and their digests.

#### Scenario: The report describes the labels
- **GIVEN** imported labels
- **WHEN** the report is written
- **THEN** it holds each of those figures with the number of rows behind it, and names the judge, the model tags and their digests

#### Scenario: A judge that always picks A is reported as fully biased
- **GIVEN** labels from a fake judge that always answers A
- **WHEN** the report is written
- **THEN** the disagreement rate is 100%, and every label is 0

### Requirement: Judge-vs-human agreement
The import SHALL write a sheet of 50 seeded train or validation rows, never test, with the prompt and both answers in
blind order, without the judge's verdict. A row whose answers the reviewer has already seen with their model names, or
has judged in another sheet, MUST be left out. The report MUST give the agreement with the reviewer's verdicts, or say
it is pending. No tool may write a verdict or overwrite a sheet that holds one.

#### Scenario: The trial sheet holds no seen or test row
- **GIVEN** results from two judge prompts over train, validation and test rows
- **WHEN** the trial sheet is exported
- **THEN** its 30 rows are train or validation rows, none of them a pair the reviewer has already seen, shown blind and without a verdict

#### Scenario: Rows the reviewer has already seen are left out
- **GIVEN** a list of pairs the reviewer has seen with their model names, and another sheet the reviewer has judged
- **WHEN** the sheet is written
- **THEN** it holds none of those rows, and still holds 50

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
