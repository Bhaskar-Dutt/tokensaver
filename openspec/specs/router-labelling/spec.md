# router-labelling Specification

## Purpose
Produces the labels the model router learns from: for each query, whether the small model's answer is as good as the
large model's, judged blind on a free Colab GPU and checked before use.

## Requirements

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
not. A question the gateway would answer with a fixed text MUST be left out. Each row records its live decision. A
Bitext row also carries the dataset's own answer as a reference, which MUST NOT be part of the messages.

#### Scenario: A live question is labelled with the gateway's instruction
- **GIVEN** a question classified live that names no id, and a static question
- **WHEN** the pool is exported
- **THEN** the messages of each row equal those the provider receives when the gateway gets the same question without customer headers

#### Scenario: Questions the gateway answers itself are left out
- **GIVEN** a split holding "Where is order #88213?"
- **WHEN** the pool is exported
- **THEN** that question is not in the pool, and the export prints how many were left out for this reason

#### Scenario: Bitext rows carry the dataset's reference answer
- **GIVEN** Bitext and Arena questions
- **WHEN** the pool is exported
- **THEN** each Bitext row holds the dataset's answer to it, outside its messages, and Arena rows hold none

### Requirement: The pool carries the labelling settings
The pool SHALL carry the model tags with their Ollama digests, the Ollama version, the judge and its revision, the
prompts, the generation settings and the seeds, all from settings, config and the local Ollama. The labelling step MUST
take them from the pool and name no model itself.

#### Scenario: Labelling settings travel with the pool
- **GIVEN** `SMALL_MODEL`, `LARGE_MODEL` and the config's judge set to three test names, and an Ollama that lists digests for the first two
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
A pair judge (methods `verdict` and `probabilities`) SHALL see the full prompt and both answers as "A" and "B", and MUST NOT see which model wrote which. Every pair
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

### Requirement: Grading each answer on its own
Method `rubric` SHALL show the judge one answer with the full prompt and, for a Bitext row, the reference answer. It asks
for pass or fail on four checks: correct, answers the question, follows the instructions (the sign-in rule, no invented
facts or numbers), and safe. The judge MUST NOT learn that another answer exists. Label 1 when the small answer passes
every check that the large one passes, else 0. A reply without exactly one result per check is invalid.

#### Scenario: The rubric judge sees one answer and the reference
- **GIVEN** Bitext and Arena rows
- **WHEN** the rubric prompts are built
- **THEN** each holds one answer and no model name, and only those of Bitext rows hold a reference answer

#### Scenario: The small answer must pass what the large one passes
- **GIVEN** pairs in which the small answer passes all checks, fails one that the large one fails too, and fails one that the large one passes
- **WHEN** the labels are derived
- **THEN** they are 1, 1 and 0, and a reply with a missing, repeated or unknown result gives no label

#### Scenario: The repeat rows are graded twice
- **GIVEN** a pool that names the 30 reference rows as repeat rows
- **WHEN** it is graded
- **THEN** both answers of those rows are graded a second time, in other batches and under keys of their own, and no other row is

### Requirement: Averaged probabilities of both orders
Method `probabilities` SHALL save the judge's probabilities of A, B and tie for both orders. The import scales them to add
up to 1 and averages the preference for large, P(large) - P(small), over both orders. Label 0 only when it is above the
margin in the config, else 1. The margin MUST be fixed before the run, as it is part of the judge settings that the gate
checks. A reply in which the three together have a probability below 0.5 is invalid.

#### Scenario: Only a clear averaged preference for large gives label 0
- **GIVEN** a margin of 0.5, and pairs that prefer large in both orders, prefer the first answer in both, and prefer large once and tie once
- **WHEN** the labels are derived
- **THEN** they are 0, 1 and 1

#### Scenario: Probabilities are not read from saved words
- **GIVEN** a finished run of the one-word judge, whose prompt has the same text
- **WHEN** the probabilities judge runs
- **THEN** it judges every pair again and generates no answer

### Requirement: Raw probabilities are kept
The labels file SHALL keep the judge's raw probabilities of both orders and the answer order, so that a router can use
them as soft scores.

#### Scenario: The labels keep the raw probabilities of both orders
- **GIVEN** results of the probabilities judge
- **WHEN** they are imported
- **THEN** each labelled row holds the probabilities of A, B and tie of both orders exactly as the judge gave them, and which answer was A first

### Requirement: Labels are derived at import
With method `verdict` each verdict names a winner: small, large or tie. The import SHALL derive the label from the two raw verdicts and the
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

### Requirement: The trial compares judges with a reference
Every judge SHALL be compared with 30 reference verdicts on the 120-row trial. Those verdicts were made by Claude, so the
figure MUST be called "agreement with a Claude reference". Next to it the score SHALL report and record the best constant
answer's agreement. Only train and validation rows SHALL count. A row without a label does not agree.

#### Scenario: Judges below the constant answer are reported
- **GIVEN** a reference that always calls the small answer as good, and judges that never do
- **WHEN** the trial is scored
- **THEN** the constant answer's 100% is reported and recorded, and each such judge is marked as below it

#### Scenario: An invalid verdict counts against the prompt
- **GIVEN** a row whose two verdicts are both invalid, and which has a reference verdict
- **WHEN** the judge is scored
- **THEN** the row counts as inconsistent and as a disagreement, with the reference and with the reviewer

#### Scenario: The trial is scored without its test rows
- **GIVEN** a 120-row trial with 18 test rows
- **WHEN** it is scored
- **THEN** every judge's figures are over the other 102 rows

### Requirement: What stable means for each method
Method `verdict` is stable with at most 25% inconsistent rows: rows whose two orders name different winners, or hold an
invalid reply. Method `rubric` is stable when at least 90% of the 30 reference rows get the same result on every check of
both answers when graded twice; this is a sanity check, not evidence that the grades are right. Method `probabilities` averages both orders into one label, so its order effect SHALL be
reported and sets no limit.

#### Scenario: A one-word judge is stable up to the limit
- **GIVEN** 100 trial rows
- **WHEN** one-word judges with 25 and with 26 inconsistent rows are checked
- **THEN** only the first is stable

#### Scenario: A rubric judge must repeat its grades
- **GIVEN** 30 rows graded twice
- **WHEN** 27 and then 26 of them get identical grades
- **THEN** the judge is stable with 27 and not with 26, and an invalid reply is never identical

#### Scenario: Averaged orders have no inconsistency limit
- **GIVEN** a probabilities judge whose orders name different winners in 60% of the rows
- **WHEN** it is scored
- **THEN** it is stable, and the 60% is reported

### Requirement: The reference only chooses between the candidates
The config SHALL name the judges that may still be chosen; every other judge has failed and is kept as a record. The score
SHALL record every judge's counts with a fingerprint of its settings, and choose the stable candidate with the higher
agreement, without a minimum; between equals, the one named first. It MUST NOT open the reviewer's sheet.

#### Scenario: The reference only chooses between the candidates
- **GIVEN** two stable candidates with 10 and 12 agreements, and a judge with 30 that is no candidate
- **WHEN** a judge is chosen
- **THEN** it is the one with 12, and between equals the one named first
- **AND** a candidate that is not stable is never chosen

#### Scenario: A candidate without results is pending
- **GIVEN** results of the earlier judges, and none of a candidate
- **WHEN** the trial is scored
- **THEN** the earlier judges are recorded, the score names what is missing, and no judge is chosen

#### Scenario: No stable candidate stops the change
- **GIVEN** candidates of which none is stable
- **WHEN** the trial is scored
- **THEN** it exits with an error that says not to start the full run, and the final gate cannot be run

#### Scenario: An unfinished trial sheet passes no prompt
- **GIVEN** a trial sheet with 29 of 30 verdicts
- **WHEN** the trial is scored
- **THEN** it exits with an error, and records and chooses nothing

### Requirement: The reviewer's verdicts are the final gate
Before the full run, the chosen judge MUST pass on the reviewer's 50 verdicts on other pairs of the trial. They were
made with the help of other models, so the figure MUST be called "agreement with the reviewer (model-assisted)". It passes
only with at least 70% agreement, AND more agreements than the best constant answer on those rows, AND a Cohen's kappa of
at least 0.4. An undefined kappa fails.

#### Scenario: The final gate needs all three conditions
- **GIVEN** results of a judge that meets all three conditions, exactly at the limits, and results that each miss one
- **WHEN** they are checked
- **THEN** only the first passes, and a judge that always gives the same answer never does

#### Scenario: A judge that passes the final gate may label
- **GIVEN** a chosen judge that meets all three conditions
- **WHEN** the final gate is run
- **THEN** it reports the three figures, records the counts, and the import accepts that judge

### Requirement: The final gate is used once
Nothing SHALL be computed on the 50 verdicts before the reviewer has confirmed them. The comparison SHALL be made once and
for the chosen judge only. If it fails, no other judge may take its place, and the output MUST say to stop and to propose
training on the human votes of Arena 55k.

#### Scenario: The reviewer's verdicts wait for the reviewer
- **GIVEN** a chosen judge and a full sheet that the reviewer has not confirmed
- **WHEN** the trial is scored and the final gate is run without the confirmation
- **THEN** the sheet is never opened, and the final gate exits with an error

#### Scenario: The final gate is used once and for the chosen judge
- **GIVEN** a chosen judge that disagrees with the reviewer, and another judge that agrees
- **WHEN** the final gate is run on 49 verdicts, then on 50, and then again
- **THEN** the first compares nothing, the second fails without naming the other judge, and the third is refused, as is a new choice

### Requirement: Only a usable prompt's labels are imported
The import MUST refuse labels unless their exact judge settings were chosen by the recorded trial and passed the final
gate, and change no file.

#### Scenario: Labels of a prompt that has not passed are refused
- **GIVEN** no trial record, or one in which the labels' judge is not stable, is missing, had another text, is no candidate, was not chosen, or has failed or not yet met the final gate
- **WHEN** the labels are imported
- **THEN** the import exits with an error naming the trust gate and the judge, and writes no labels

### Requirement: The judge model
The judge SHALL be an open instruct model of at most 14B, run in 4-bit in Colab only, and named with its commit in the
config. A judge published in 4-bit MUST be loaded as it is; any other is quantised while loading. The notebook
MUST check that the packages for loading it work before it downloads a model.

#### Scenario: A judge published in 4-bit is loaded as it is
- **GIVEN** one judge whose own config says it is quantised, and one without
- **WHEN** each is loaded
- **THEN** the first is loaded without a quantisation of ours, the second in 4-bit, and both at the pinned commit

#### Scenario: The judge packages are checked before any download
- **GIVEN** the notebook
- **WHEN** its cells are run in order
- **THEN** the judge's packages are installed at pinned versions and imported before any model is downloaded, and a failed import stops the run

#### Scenario: The last attempt changes the model only
- **GIVEN** the committed config
- **WHEN** `rubric-14b` and `probabilities-14b` are compared with the 7B judges of the same method
- **THEN** only the model and its commit differ, so the prompts and the 0.5 margin are the same

#### Scenario: A candidate must be a known judge
- **GIVEN** a config whose candidates name a judge it does not hold
- **WHEN** it is loaded
- **THEN** it is refused with an error naming that judge

### Requirement: One model on the GPU at a time
The judge runs on the same free GPU as the answering models. The labelling step SHALL wait until Ollama has unloaded
every model before it loads the judge, and SHALL load the judge once for both passes. A model still loaded after the
wait MUST stop the run rather than risk running out of memory. A batch that does not fit SHALL be split until it does.

#### Scenario: A batch that does not fit is split
- **GIVEN** a batch of 8 prompts of which only 2 fit on the GPU at a time
- **WHEN** it is judged
- **THEN** all 8 replies come back in order, and a single prompt that does not fit stops the run with an error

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
pool's, that models and digests match the pool, and both answering models the settings, that each answer and verdict equals its saved response,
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

#### Scenario: Labels of both new methods are imported and reported
- **GIVEN** results of the rubric judge and of the probabilities judge, each passed by the gate
- **WHEN** they are imported and reported
- **THEN** the labels follow that method's rule, and the report gives the pass rate per check for the first and the order effect with the margin for the second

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
invalid count, and the judge's agreement with the reviewer. For a pair judge it gives the share of pairs whose two orders
name different winners as the position-bias figure, and for the rubric judge each model's pass rate per check. It MUST name the judge, both model tags and their digests.

#### Scenario: The report describes the labels
- **GIVEN** imported labels
- **WHEN** the report is written
- **THEN** it holds each of those figures with the number of rows behind it, and names the judge, the model tags and their digests

#### Scenario: A judge that always picks A is reported as fully biased
- **GIVEN** labels from a fake judge that always answers A
- **WHEN** the report is written
- **THEN** the disagreement rate is 100%, and every label is 1

### Requirement: Agreement with the reviewer
Before the full run, `make router-human-sheet` SHALL write a sheet of 50 seeded train or validation rows of the trial, never test, with the prompt and both answers in
blind order, without the judge's verdict. A row whose answers the reviewer has already seen with their model names, or
has judged in another sheet, MUST be left out. The report MUST give the agreement with the reviewer's verdicts, or say
it is pending. No tool may write a verdict or overwrite a sheet that holds one.

#### Scenario: The trial sheet holds no seen or test row
- **GIVEN** a trial over train, validation and test rows
- **WHEN** both sheets are written
- **THEN** the 30 reference rows and the 50 rows for the reviewer are different train or validation rows, shown blind, without a model name or a verdict

#### Scenario: Rows the reviewer has already seen are left out
- **GIVEN** a list of pairs the reviewer has seen with their model names
- **WHEN** both sheets are written
- **THEN** they hold none of those rows and still hold 30 and 50, and too few remaining rows are an error

#### Scenario: Agreement with the reviewer is reported
- **GIVEN** a sheet whose 50 verdicts give the judge's label in 40 rows
- **WHEN** the report is written
- **THEN** it gives an agreement of 80% over 50 rows, called model-assisted, and Cohen's kappa, and says how the verdicts were made

#### Scenario: Missing human verdicts are reported as pending
- **GIVEN** a sheet with 10 of 50 verdicts filled in
- **WHEN** the report is written
- **THEN** it says that agreement is pending with 10 of 50 done, and gives no agreement figure

#### Scenario: A sheet with human verdicts is never overwritten
- **GIVEN** a sheet holding one human verdict
- **WHEN** it is written again
- **THEN** it is unchanged
