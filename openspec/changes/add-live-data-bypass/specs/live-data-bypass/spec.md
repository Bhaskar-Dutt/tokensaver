# Spec Delta: live-data-bypass

## Purpose

Decide, for every chat completion, whether its answer depends on one customer's own order, payment, refund,
invoice or account state ("live") or not ("static"), so that live requests never reach an answer cache, and fall
on the live side whenever the decision cannot be made.

## ADDED Requirements

### Requirement: Intent labels
Each of the 27 Bitext intents SHALL be labelled `live` or `static` in one committed configuration file. `live`
means answering needs a specific customer's order, payment, refund, invoice or account state; `static` means a
policy or how-to answer. Training MUST refuse to start when an intent is unlabelled, labelled twice, or not a
Bitext intent.

#### Scenario: An unlabelled intent stops training
- **GIVEN** an intent label file that leaves out the intent `review`
- **WHEN** classifier training starts
- **THEN** it exits with an error naming `review`
- **AND** no model file is written

### Requirement: Training data
The classifier SHALL be trained on Bitext queries of the committed `train` split and tuned on those of the
`validation` split only, labelled by their intent. Training MUST NOT read the test split, the replay set or the
hard cases. The model file MUST record the manifest's SHA-256 and the row counts used.

#### Scenario: Classifier trained only on train/validation
- **GIVEN** the committed manifest and split files, and test, replay and hard-case files that cannot be read
- **WHEN** the classifier is trained
- **THEN** training succeeds, and every query it fitted on has split `train` in the manifest
- **AND** every query used to choose the threshold has split `validation` in the manifest
- **AND** the model file records the manifest's SHA-256 and the train and validation row counts

### Requirement: Threshold choice
The threshold SHALL be the highest score at which live recall on the validation queries is 99% or more. The model
file MUST record the threshold with the validation recall and precision at that threshold, and training MUST fail
if no threshold reaches 99%.

#### Scenario: The threshold keeps 99% live recall on validation
- **GIVEN** 100 live validation queries whose scores are 0.10, 0.20, and 98 at 0.90, and 100 static queries scored at 0.05
- **WHEN** the threshold is chosen
- **THEN** it is 0.20, the highest score with live recall of 99% or more
- **AND** the model file records recall 0.99 and precision 1.0 at that threshold

### Requirement: Hard-case evaluation
A set of about 100 hand-checked queries, each labelled live or static, SHALL include near-identical live/static
pairs and phrasings unlike Bitext's templates. An evaluation MUST report live recall, precision and counts for the
Bitext validation queries and for the hard cases separately. The hard cases MUST NOT be used to train or tune.

#### Scenario: The evaluation reports both sets
- **GIVEN** a trained model, the validation queries and the hard cases
- **WHEN** the evaluation runs
- **THEN** its report lists live recall, precision, and live and static counts for the validation queries and, separately, for the hard cases
- **AND** it names the threshold it used

### Requirement: Hard-case recall floor
Until the reviewer records a review of the hard cases, their results SHALL only be reported. While a recorded review
matches the hard-case file's SHA-256, the evaluation MUST fail when hard-case live recall is below 95%; a hard-case
file that no longer matches its review MUST fail the evaluation until reviewed again. A review MUST be recorded only
interactively, from a terminal.

#### Scenario: Hard cases are report-only until reviewed
- **GIVEN** hard cases with no recorded review, and a model whose hard-case live recall is 0.90
- **WHEN** the evaluation runs
- **THEN** it passes, reports live recall 0.90 for the hard cases, and states that they are not yet reviewed

#### Scenario: Reviewed hard cases need 95% live recall
- **GIVEN** hard cases whose recorded review matches the file, and a model whose hard-case live recall is 0.93
- **WHEN** the evaluation runs
- **THEN** it fails with an error naming the hard-case live recall 0.93 and the 95% floor
- **AND** with a model whose hard-case live recall is 0.96 it passes

#### Scenario: Hard cases changed after their review fail the evaluation
- **GIVEN** a recorded review, and a hard-case file edited after it
- **WHEN** the evaluation runs
- **THEN** it fails with an error saying the hard cases changed since their review and must be reviewed again

#### Scenario: A review is recorded only from a terminal
- **GIVEN** the review command run with its input not connected to a terminal
- **WHEN** it starts
- **THEN** it exits with an error and records no review

### Requirement: Per-request decision
Before the provider call, the gateway SHALL score every user message of a chat completion and take the highest
score. The request is live when that score is at or above the threshold, and static otherwise. The threshold MUST
come from `LIVE_DATA_THRESHOLD` when it is set, or else from the model file, and MUST be between 0 and 1.

#### Scenario: A question about one customer's refund is live
- **GIVEN** a model that scores "where is my refund" 0.93 and "what is your refund policy" 0.04, with threshold 0.40
- **WHEN** each is sent as a chat completion
- **THEN** "where is my refund" is live and "what is your refund policy" is static

#### Scenario: Any live user message makes the conversation live
- **GIVEN** a conversation whose first user message scores 0.85 and whose last user message scores 0.10, with threshold 0.40
- **WHEN** it is sent as a chat completion
- **THEN** the request is live with score 0.85

#### Scenario: Threshold read from config
- **GIVEN** a model file with threshold 0.40 and a user message that scores 0.30
- **WHEN** the request is sent with `LIVE_DATA_THRESHOLD=0.25`
- **THEN** it is live
- **AND** with `LIVE_DATA_THRESHOLD` unset the same request is static

#### Scenario: A threshold outside 0 to 1 is refused
- **GIVEN** `LIVE_DATA_THRESHOLD=1.5`
- **WHEN** the gateway starts
- **THEN** it exits with an error naming `LIVE_DATA_THRESHOLD`

### Requirement: Live requests bypass response caches
A live request SHALL NOT be read from or written to any response cache. A static, non-streaming request MUST be
looked up in the response cache and answered from it on a hit; on a miss its successful answer MUST be stored.
Streaming requests MUST NOT use a response cache. The projected prompt cache is not a response cache.

#### Scenario: Live query bypasses cache
- **GIVEN** a response cache that holds an answer for "where is my order", and a model that classifies it live
- **WHEN** the request is sent without streaming
- **THEN** the response cache is neither read nor written, and the answer comes from the provider with route `large`

#### Scenario: A static query uses the response cache
- **GIVEN** a model that classifies "what is your refund policy" static, and an empty response cache
- **WHEN** the request is sent twice without streaming
- **THEN** the first answer comes from the provider and is stored in the response cache
- **AND** the second is answered from the response cache with route `cache`, and the provider is called once in total

### Requirement: Fail safe
When the decision cannot be made, the request SHALL be treated as live, with no score, and still be answered. This
applies when the model file is missing or unreadable, was trained on another embedding model, `EMBEDDING_MODEL` is
not set, the request has no user text, scoring raises, or scoring takes longer than `LIVE_DATA_TIMEOUT_S`. Each
cause MUST be logged as a warning naming it.

#### Scenario: Missing model fails safe
- **GIVEN** `LIVE_DATA_MODEL` names a file that does not exist
- **WHEN** the gateway starts and receives "what is your refund policy" without streaming
- **THEN** it starts and logs a warning naming the missing file
- **AND** the request is answered, treated as live with no score, and the response cache is neither read nor written

#### Scenario: A model trained on another embedding model fails safe
- **GIVEN** a model file recording embedding model `other/model` while `EMBEDDING_MODEL` is `BAAI/bge-small-en-v1.5`
- **WHEN** the gateway starts and receives a request
- **THEN** it logs a warning naming both models, and the request is treated as live with no score

#### Scenario: A slow classifier fails safe
- **GIVEN** `LIVE_DATA_TIMEOUT_S=0.1` and a classifier that takes 1 second
- **WHEN** a request is sent
- **THEN** the request is answered, treated as live with no score, and a warning names the timeout

### Requirement: Logged decision
Every request-log row of a classified request SHALL record the decision as `live_data` (true or false) and the score
as `live_score`, which MUST be empty when the decision came from the fail-safe rule. Rows written before this
change keep both empty.

#### Scenario: Decision and score are logged
- **GIVEN** threshold 0.40, and requests whose highest user-message scores are 0.83 and 0.12
- **WHEN** both are answered
- **THEN** their rows hold `live_data` true with `live_score` 0.83, and `live_data` false with `live_score` 0.12
