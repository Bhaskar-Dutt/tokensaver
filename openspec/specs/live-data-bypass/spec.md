# live-data-bypass Specification

## Purpose

Decide, for every chat completion, whether its answer depends on one customer's own order, payment, refund,
invoice or account state ("live") or not ("static"), so that live requests never reach an answer cache, and fall
on the live side whenever the decision cannot be made. Rules catch identifiers and non-English queries before a
classifier trained on Bitext and on synthetic query-level data decides the rest.

## Requirements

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
The classifier SHALL be trained on `train` rows and tuned on `validation` rows only: the Bitext queries of the
committed splits, labelled by intent, and the committed synthetic queries, labelled by category. Training MUST NOT
read the test split, the replay set or either hard-case set. The model file MUST record the SHA-256 of the manifest
and of the synthetic file, and the row counts used.

#### Scenario: Classifier trained only on train/validation
- **GIVEN** the committed manifest, split files and synthetic file, and test, replay, dev hard-case and test hard-case files that cannot be read
- **WHEN** the classifier is trained
- **THEN** training succeeds, and every query it fitted on has split `train` in the manifest or in the synthetic file
- **AND** every query used to choose the threshold has split `validation` there
- **AND** the model file records both SHA-256 fingerprints and each source's train and validation row counts

### Requirement: Synthetic query-level data
Synthetic queries SHALL be generated for each category of a committed category list and take its label: `live`
for questions about the asker's own data, `static` for general questions on the same topics. They MUST be English
and hold no identifier, record their category, style and generator, and be described in a data card. They MUST be
split into train and validation by near-duplicate cluster. A query near-duplicating a dev hard case, a test query
or a replay query MUST be dropped.

#### Scenario: Synthetic queries take their category's label
- **GIVEN** a category list with the live category `my_balances` and the static category `loyalty_giftcards_general`, and a fake generator
- **WHEN** the synthetic queries are generated
- **THEN** every query of `my_balances` is live and every query of `loyalty_giftcards_general` is static
- **AND** each records its category, style and generator

#### Scenario: A synthetic query a rule or a dev hard case would catch is dropped
- **GIVEN** generated queries "my order 88213 never came", "¿Dónde está mi pedido?", and one with cosine 0.99 to a dev hard case
- **WHEN** the synthetic queries are generated
- **THEN** none of the three is in the synthetic file
- **AND** the data card counts the dropped queries by reason

#### Scenario: A synthetic query that near-duplicates a held-out query is dropped
- **GIVEN** generated queries with cosine 0.99 to a `queries_test` query and to a `replay_test` query
- **WHEN** the synthetic queries are generated
- **THEN** neither is in the synthetic file
- **AND** the data card counts them under their own drop reason, and names neither text

#### Scenario: Near-duplicate synthetic queries share a split
- **GIVEN** two generated queries whose embeddings have cosine 0.99
- **WHEN** the synthetic queries are split
- **THEN** both are in the same split

#### Scenario: Generation is repeated from its cache
- **GIVEN** a completed generation
- **WHEN** it runs again
- **THEN** the generator is not called, and the synthetic file is byte-identical

### Requirement: Static synthetic queries stay general
Static categories SHALL be generated with a prompt that asks for general questions about how the shop works, never
about the asker's own order, parcel, card, payment, account state or past events. A static query matching a
personal pattern ("my" followed by an order, account or payment noun; "I" followed by a past event such as placed,
paid, haven't received or was declined) MUST be dropped and counted in the data card. Live queries MUST NOT be
dropped for it.

#### Scenario: A static query that sounds personal is dropped
- **GIVEN** generated static queries "I placed an order but I haven't received it yet.", "my card was declined, why" and "how long does delivery take", and the live query "why was my card declined"
- **WHEN** the synthetic queries are generated
- **THEN** neither personal static query is in the synthetic file, and the other two are
- **AND** the data card counts 2 drops under `personal`

### Requirement: How-to questions are not dropped as personal
From a how-to frame ("how do I", "how can I", "can I", "should I", "where do I", "is it possible to") to the end of
its sentence, a personal pattern SHALL NOT drop a static synthetic query. A sentence that also holds a state frame
("do I have", "did I", "what is my", "where is my", "is my", "am I") MUST get no exemption. A bare "can I" MUST NOT
exempt "my" plus an order, parcel, delivery, payment, refund, invoice or account noun later in its sentence.

#### Scenario: A how-to question with a personal pattern is kept
- **GIVEN** generated static queries "How do I delete my account?", "How can I update my payment card?", "Can I use my gift card balance online?", "Should I keep my receipt?", "Where do I find my invoices?" and "Is it possible to cancel my subscription?"
- **WHEN** the synthetic queries are generated
- **THEN** all six are in the synthetic file, and none is counted under `personal`

#### Scenario: A state question with a personal pattern is dropped
- **GIVEN** generated static queries "Do I have a refund pending on my account?", "Did I get charged twice for my order?", "What is my order status?", "Where is my parcel?", "Is my payment through yet?", "Am I getting a refund for my return?" and "Can I see what is my order status?"
- **WHEN** the synthetic queries are generated
- **THEN** none of the seven is in the synthetic file, and all seven are counted under `personal`

#### Scenario: A can-I question about the asker's own order is dropped
- **GIVEN** generated static queries "Can i get a delivery update on my parcel please" and "Can I use my gift card balance online?"
- **WHEN** the synthetic queries are generated
- **THEN** only "Can I use my gift card balance online?" is in the synthetic file, and 1 drop is counted under `personal`

### Requirement: Synthetic labels follow Bitext's account boundary
A live-category query (not `someone_elses_data`) about sign-in or sign-up trouble, a password, verifying an email,
reactivating an account or changing a delivery address SHALL be labelled static, as Bitext labels
`recover_password`, `registration_problems` and `change_shipping_address`. A query about an account's current state
or the asker's own data MUST stay live. The data card MUST list the relabelled ids, and the personal filter MUST
NOT drop them.

#### Scenario: Account-access troubleshooting is static
- **GIVEN** generated live queries "I cant signin in", "My password is to long to submit", "Can I verify email", "Can I reactivate account" and "I can't log in to my account"
- **WHEN** the synthetic queries are generated
- **THEN** all five are in the synthetic file labelled static, in their live category, and none is counted under `personal`
- **AND** the data card lists each one's id under the account boundary

#### Scenario: Changing a delivery address is static
- **GIVEN** generated live queries "i want to change my delivery location what are the options" and "Can you please update my shipping address on my account?"
- **WHEN** the synthetic queries are generated
- **THEN** both are in the synthetic file labelled static

#### Scenario: A question about an account's current state stays live
- **GIVEN** generated live queries "why is my account disabled", "is my account locked", "Is my email address verified" and "i forgot my password what's my email and birthdate", and the `someone_elses_data` query "my wife can't sign in to her account"
- **WHEN** the synthetic queries are generated
- **THEN** all five are in the synthetic file labelled live

### Requirement: Reviewer relabels override the filters
A query the review file relabels SHALL take its new label even where the account boundary would give another, and
the personal and language filters MUST NOT drop it. The identifier, held-out and dev hard-case filters MUST still
apply to it.

#### Scenario: A relabelled query is never dropped by the personal or language filters
- **GIVEN** generated live queries "Can I change my password if my account is locked?", which matches a personal pattern, and "¿Dónde está mi pedido?", which the language filter drops, and a review file that relabels both static
- **WHEN** the synthetic queries are generated
- **THEN** both are in the synthetic file labelled static, and nothing is counted under `personal` or `non_english`

### Requirement: Label conflicts keep the live query
When generated queries labelled live and static are near-duplicates (cosine 0.98 or more), the live ones SHALL be
kept and the static ones MUST be dropped and counted under `label_conflict` in the data card. A cluster of one label
MUST NOT be dropped for it.

#### Scenario: A label conflict keeps the live query
- **GIVEN** the live query "can i cancel order" and a static query whose embedding has cosine 0.99 with it
- **WHEN** the synthetic queries are generated
- **THEN** the live query is in the synthetic file, labelled live, and the static one is not
- **AND** the data card counts 1 drop under `label_conflict`

### Requirement: Synthetic data spot-check
Before training, a spot-check file SHALL hold a stratified random sample of 5 synthetic queries per category. It
MUST list first, flagged for the reviewer, every static synthetic query that has a first-person word (I, me, my)
within three words of an account noun. First-person words from a question frame ("how do I", "can I", "should I")
to the end of its sentence MUST NOT count. Flags MUST NOT change or drop any query.

#### Scenario: The spot-check sample is stratified by category
- **GIVEN** synthetic queries in 20 categories
- **WHEN** the spot-check file is written
- **THEN** its sample holds exactly 5 queries of each category, 100 in all

#### Scenario: Static queries that sound personal are listed first
- **GIVEN** the static synthetic queries "i keep forgetting my password" and "how do loyalty points work"
- **WHEN** the spot-check file is written
- **THEN** "i keep forgetting my password" is listed as flagged before the sample, and "how do loyalty points work" is not flagged
- **AND** both are still in the synthetic file

#### Scenario: A question frame is not flagged
- **GIVEN** the static synthetic queries "how do I change my password" and "I want to update my email address"
- **WHEN** the spot-check file is written
- **THEN** "I want to update my email address" is flagged, and "how do I change my password" is not

### Requirement: Spot-check decisions are kept
Queries the reviewer removes or relabels SHALL be listed in a committed review file with id, label, text, reason
and reviewer. On every later run a removal MUST be dropped (matched by text and label) and a relabel MUST take its new
label (matched by text); training MUST accept that label. The data card MUST list each with its id and reason.
Speaker labels ("Customer 3:", "User:") MUST be stripped before any filter.

#### Scenario: A query the reviewer removed stays removed
- **GIVEN** a completed generation, and a review file that removes one of its queries by id, label and text
- **WHEN** the generation runs twice more
- **THEN** neither run's synthetic file holds that query, and every other query keeps its id
- **AND** each run's data card lists the removal with its id and reason

#### Scenario: A query the reviewer relabelled takes its new label
- **GIVEN** a live query, and a review file that relabels it static by id and text
- **WHEN** the generation runs twice
- **THEN** each run's synthetic file holds the query labelled static, in its original category
- **AND** each data card lists the relabel with its id and reason, and training accepts the row

#### Scenario: Speaker prefixes are stripped
- **GIVEN** generated lines "Customer 3: where is my wife's order?" and "User: is my dad's parcel here yet?"
- **WHEN** they are parsed into messages
- **THEN** the messages are "where is my wife's order?" and "is my dad's parcel here yet?"

### Requirement: Threshold choice
The threshold SHALL be the highest score at which live recall is 99% or more on the Bitext validation queries.
The model file MUST record the threshold with the recall and precision of the Bitext and synthetic validation parts
at that threshold, and the ids of the synthetic validation live queries it misses. Training MUST fail if either
part has no live query.

#### Scenario: The threshold keeps 99% live recall on validation
- **GIVEN** 100 live Bitext validation queries whose scores are 0.10, 0.20, and 98 at 0.90, and 100 static queries scored at 0.05
- **WHEN** the threshold is chosen
- **THEN** it is 0.20, the highest score with live recall of 99% or more on Bitext validation
- **AND** the model file records Bitext recall 0.99 and precision 1.0 at that threshold

#### Scenario: The threshold is chosen on Bitext validation
- **GIVEN** training data with a synthetic validation live query that points the static way
- **WHEN** the classifier is trained
- **THEN** its threshold is the Bitext validation part's threshold, not the lower synthetic one
- **AND** the model file records synthetic recall below 1 and lists that query's id among the misses

### Requirement: Grid setting choice
Training SHALL measure every grid setting (C, synthetic weight) at its own threshold for 99% live recall on Bitext
validation. Among settings passing every recall gate there (99% Bitext, 97% synthetic) it MUST choose the highest
Bitext precision, ties within 0.005 won by the lower synthetic weight, then the lower C. If none passes, it MUST
choose the highest synthetic recall and record the failure. The model file MUST list every setting.

#### Scenario: The passing setting with the highest Bitext precision is chosen
- **GIVEN** settings (C 10, weight 1) with Bitext precision 0.910 and synthetic recall 0.796, (C 0.1, weight 20) with 0.534 and 0.990, and (C 1, weight 20) with 0.620 and 0.970, each at its 99%-recall threshold
- **WHEN** the setting is chosen
- **THEN** it is C 1, weight 20: the most precise setting misses the 97% synthetic gate

#### Scenario: A precision tie among passing settings is broken by lower synthetic weight
- **GIVEN** passing settings (C 10, weight 20) with Bitext precision 0.800 and (C 1, weight 5) with 0.797
- **WHEN** the setting is chosen
- **THEN** it is C 1, weight 5, the lower synthetic weight
- **AND** between tied settings of equal weight, the lower C wins

#### Scenario: If no setting passes, the highest synthetic recall is chosen
- **GIVEN** training data on which no grid setting reaches 97% synthetic validation recall
- **WHEN** the classifier is trained
- **THEN** the chosen setting has the highest synthetic validation recall of the grid
- **AND** the model file records that the chosen setting does not pass the gates

#### Scenario: Every grid setting is reported at its operating point
- **GIVEN** a trained classifier
- **WHEN** its model file is read
- **THEN** it lists all nine settings with average precision, threshold, Bitext recall and precision, synthetic recall, Arena live share and whether they pass the gates, and names the chosen one, whose threshold is the model's

### Requirement: Hard-case evaluation
Two hand-checked sets of queries labelled live or static SHALL exist, with live/static pairs and phrasings unlike
Bitext: the dev hard cases, which shaped the rules and synthetic data, and the test hard cases, written apart from
them. An evaluation MUST report live recall, precision and counts of the gateway's decision (rules, then classifier)
for Bitext validation and for each hard-case set. The hard cases MUST NOT be used to train or tune.

#### Scenario: The evaluation reports every set
- **GIVEN** a trained model, the validation queries, and dev and test hard cases
- **WHEN** the evaluation runs
- **THEN** its report lists live recall, precision, and live and static counts for the validation queries, the dev hard cases and the test hard cases, separately
- **AND** it names the threshold it used and how often each rule fired in each set

#### Scenario: The evaluation runs without a test set
- **GIVEN** no test hard-case file, and validation live recall of 99% or more
- **WHEN** the evaluation runs
- **THEN** it passes, and states that there is no test set yet

#### Scenario: Misclassified test cases are named only by id
- **GIVEN** a misclassified test hard case
- **WHEN** the evaluation writes its report
- **THEN** the report lists that case's id and label, and not its text

### Requirement: Validation recall gate
The evaluation SHALL fail when the classifier's live recall is below 99% on Bitext validation or below 97% on
synthetic validation. Its report MUST show each part's gate and list the synthetic validation live queries the
classifier misses, by id.

#### Scenario: Synthetic validation below 97% live recall fails the evaluation
- **GIVEN** Bitext validation live recall of 99% or more, and synthetic validation live recall below 97%
- **WHEN** the evaluation runs
- **THEN** it fails, naming synthetic validation
- **AND** its report lists the missed synthetic queries by id, and synthetic recall of 97% or more would pass

### Requirement: Hard-case recall floor
Dev hard cases SHALL only be reported. Test hard cases SHALL only be reported until the reviewer records a review;
while it matches the test file's SHA-256, the evaluation MUST fail when their live recall is below 95%, and a test
file changed since its review MUST fail it until reviewed again. A review MUST be recorded only from a terminal. A
test case that near-duplicates a training query MUST fail the evaluation.

#### Scenario: Hard cases are report-only until reviewed
- **GIVEN** test hard cases with no recorded review, and a decision whose test live recall is 0.90
- **WHEN** the evaluation runs
- **THEN** it passes, reports live recall 0.90 for the test hard cases, and states that they are not yet reviewed

#### Scenario: Reviewed hard cases need 95% live recall
- **GIVEN** test hard cases whose recorded review matches the file, and a decision whose test live recall is 0.93
- **WHEN** the evaluation runs
- **THEN** it fails with an error naming the test live recall 0.93 and the 95% floor
- **AND** with a decision whose test live recall is 0.96 it passes

#### Scenario: Hard cases changed after their review fail the evaluation
- **GIVEN** a recorded review, and a test hard-case file edited after it
- **WHEN** the evaluation runs
- **THEN** it fails with an error saying the test hard cases changed since their review and must be reviewed again

#### Scenario: Dev hard cases are never gated
- **GIVEN** dev hard cases with live recall 0.79, and reviewed test hard cases with live recall 0.96
- **WHEN** the evaluation runs
- **THEN** it passes and reports live recall 0.79 for the dev hard cases

#### Scenario: A test case that near-duplicates training data fails the evaluation
- **GIVEN** a test hard case whose embedding has cosine 0.99 to a synthetic training query
- **WHEN** the evaluation runs
- **THEN** it fails with an error naming that test case's id, and not its text

#### Scenario: A review is recorded only from a terminal
- **GIVEN** the review command run with its input not connected to a terminal
- **WHEN** it starts
- **THEN** it exits with an error and records no review

### Requirement: Rules before the classifier
Before scoring, the gateway SHALL check every user message for an identifier (an order, account, invoice or
tracking number, an email address, or an id such as C-0042 or #123) and for another language: langdetect, with a
fixed seed, reads it as non-English and under half its words are in an English vocabulary built only from train
queries (Bitext, plus words in 20 or more English Arena ones). If a rule fires, the request MUST be live without
being scored, and the decision MUST name the rule.

#### Scenario: An order number makes a request live
- **GIVEN** a model that scores "what's the status of order 88213" 0.05, with threshold 0.40
- **WHEN** it is sent as a chat completion
- **THEN** the request is live with no score, its decision names the rule `identifier`, and the encoder is not called

#### Scenario: An email address makes a request live
- **GIVEN** the user message "send the receipt to jane.doe@example.com"
- **WHEN** it is sent as a chat completion
- **THEN** the request is live with no score, and its decision names the rule `identifier`

#### Scenario: A non-English query is live
- **GIVEN** the user message "Pourquoi ma commande n'est pas arrivée ?"
- **WHEN** it is sent as a chat completion
- **THEN** the request is live with no score, and its decision names the rule `non_english`

#### Scenario: A number that is not an identifier fires no rule
- **GIVEN** a model that scores "do you ship orders over $100 for free?" 0.05, with threshold 0.40
- **WHEN** it is sent as a chat completion
- **THEN** the request is static with score 0.05

#### Scenario: Language detection is repeatable
- **GIVEN** a short message that langdetect could read as more than one language
- **WHEN** the same message is decided 20 times, in separate requests
- **THEN** every decision is the same

#### Scenario: An English query langdetect misreads fires no rule
- **GIVEN** an English vocabulary holding every word of "How long does delivery take?", which langdetect reads as Afrikaans, and a model that scores it 0.05, with threshold 0.40
- **WHEN** it is sent as a chat completion
- **THEN** the request is static with score 0.05, and no rule fires

#### Scenario: The English vocabulary is built only from train queries
- **GIVEN** a data directory whose validation queries hold words the train queries lack, whose test, replay and hard-case files are unreadable, and whose words "arena" and "prompt" are in 15 English Arena train queries
- **WHEN** the English vocabulary is built with a minimum of 15 English Arena queries, and again with 16
- **THEN** the first holds exactly the Bitext train words plus "arena" and "prompt", and the second only the Bitext train words
- **AND** neither holds a word found only in validation rows, and with no Arena query called English it holds only the Bitext train words

### Requirement: Per-request decision
When no rule fires, the gateway SHALL score every user message of a chat completion before the provider call and
take the highest score. The request is live when that score is at or above the threshold, and static otherwise. The threshold MUST
come from `LIVE_DATA_THRESHOLD` when it is set, or else from the model file, and MUST be between 0 and 1. At
startup, the gateway MUST score one fixed request through the same path before taking requests.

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

#### Scenario: The first request after startup gets a score
- **GIVEN** `LIVE_DATA_TIMEOUT_S=0.1` and an encoder whose first encode takes 0.3 seconds
- **WHEN** the gateway starts and receives its first request, which scores 0.93 with threshold 0.40
- **THEN** the request is live with score 0.93, and no warning is logged

#### Scenario: A threshold outside 0 to 1 is refused
- **GIVEN** `LIVE_DATA_THRESHOLD=1.5`
- **WHEN** the gateway starts
- **THEN** it exits with an error naming `LIVE_DATA_THRESHOLD`

### Requirement: Live requests bypass response caches
A live request SHALL NOT be read from or written to any response cache, whether the provider answers it or the
gateway gives a fixed answer (`live-account-context`). A static, non-streaming request MUST be looked up in the
response cache and answered from it on a hit; on a miss its successful answer MUST be stored. Streaming requests
MUST NOT use a response cache. The projected prompt cache is not a response cache.

#### Scenario: Live query bypasses cache
- **GIVEN** a response cache that holds an answer for "where is my order", a model that classifies it live, and a request signed for a verified customer
- **WHEN** the request is sent without streaming
- **THEN** the response cache is neither read nor written, and the answer comes from the provider with route `large`

#### Scenario: A fixed live answer bypasses cache
- **GIVEN** a response cache that holds an answer for "where is my order O-000012", which the identifier rule decides live
- **WHEN** the request is sent with no customer headers, without streaming
- **THEN** the response cache is neither read nor written, and the answer is the sign-in text with route `fixed`

#### Scenario: A static query uses the response cache
- **GIVEN** a model that classifies "what is your refund policy" static, and an empty response cache
- **WHEN** the request is sent twice without streaming
- **THEN** the first answer comes from the provider and is stored in the response cache
- **AND** the second is answered from the response cache with route `cache`, and the provider is called once in total

### Requirement: Fail safe
When the decision cannot be made, the request SHALL be treated as live, with no score, and still be answered. This
applies when the model file or the English vocabulary is missing or unreadable, the model was trained on another
embedding model, `EMBEDDING_MODEL` is not set, the request has no user text, scoring raises, or scoring takes longer
than `LIVE_DATA_TIMEOUT_S`. Each cause MUST be logged as a warning naming it.

#### Scenario: Missing model fails safe
- **GIVEN** `LIVE_DATA_MODEL` names a file that does not exist
- **WHEN** the gateway starts and receives "what is your refund policy" without streaming
- **THEN** it starts and logs a warning naming the missing file
- **AND** the request is answered, treated as live with no score, and the response cache is neither read nor written

#### Scenario: A missing English vocabulary fails safe
- **GIVEN** `LIVE_DATA_VOCABULARY` names a file that does not exist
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
Every request-log row of a classified request SHALL record the decision as `live_data`, the score as `live_score`,
and the reason as `live_reason`: `classified`, the rule that fired, or the fail-safe cause. `live_score` MUST be empty
unless the classifier decided. The row MUST NOT hold message text or a matched identifier. Rows written before
this change keep all three empty.

#### Scenario: Decision and score are logged
- **GIVEN** threshold 0.40, and requests whose highest user-message scores are 0.83 and 0.12
- **WHEN** both are answered
- **THEN** their rows hold `live_data` true with `live_score` 0.83, and `live_data` false with `live_score` 0.12
- **AND** both rows hold `live_reason` `classified`

#### Scenario: A rule decision is logged without the identifier
- **GIVEN** the user message "what's the status of order 88213"
- **WHEN** it is answered
- **THEN** its row holds `live_data` true, an empty `live_score` and `live_reason` `identifier`
- **AND** no column of the row holds 88213
