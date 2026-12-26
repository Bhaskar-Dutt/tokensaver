# Tasks

## 1. Labels, settings and dependencies

- [x] 1.1 Write `config/live_data_intents.yaml` with the mapping of design decision 1 as approved in review (9 live,
  18 static, a `reason` for each ambiguous intent). Add a loader that checks the file names exactly the 27
  intents of the prepared Bitext data, each once. Check: the loader accepts the file, and it names the intent in
  its error for a missing, duplicated or unknown one.
- [x] 1.2 Move `sentence-transformers` to the main dependencies and add `scikit-learn` to the dev group
  (`uv add`). Check that `uv.lock` updates and `make lint` passes.
- [x] 1.3 Add `embedding_model`, `embedding_device`, `live_data_model`, `live_data_threshold` (in [0, 1]) and
  `live_data_timeout_s` (greater than 0) to `Settings` (decision 11). Add `test_a_threshold_outside_0_to_1_is_refused`
  and check that it passes and the existing settings tests still pass.

## 2. Training and threshold

- [x] 2.1 Write `src/tokensaver/classifier/model.py`:
  - reading and writing the JSON model file of decision 4;
  - numpy scoring;
  - the threshold choice of decision 3.

  Add `test_the_threshold_keeps_99_live_recall_on_validation`, and check that it passes.
- [x] 2.2 Write `scripts/train_live_data.py` and `make train-live-data` (decision 2). The script reads only the two
  split files, checks every row against the manifest, reads cached vectors, and picks C on validation. Add
  `test_an_unlabelled_intent_stops_training` and `test_classifier_trained_only_on_train_validation`. The second
  test uses a synthetic data directory whose test, replay and hard-case files are unreadable. Check that both pass.
- [x] 2.3 Run `make train-live-data` on the real data. Check that:
  - it exits 0 and writes `models/live_data/classifier.json`;
  - a second run writes a byte-identical file.

  Report the chosen C, the threshold, validation live recall and precision, and the Arena validation live share.

## 3. Mock account service and the customer-data slot

- [x] 3.1 Write `src/tokensaver/accounts/` (decision 8): the record dataclasses, the `AccountService` protocol,
  `MockAccountService` (generated with `random()` only, made-up names, `@example.com` emails), and
  `render_customer_block`. Add these tests and check that they pass:
  - `test_mock_service_returns_seeded_data_deterministically`;
  - `test_seeded_data_holds_no_real_customer_data`;
  - `test_records_belong_to_their_customer`;
  - `test_an_unknown_id_is_not_found`.
- [x] 3.2 Add `customer_block` to `build_layout` (decision 7). Add
  `test_customer_data_does_not_change_the_prefix_hash`, and check that it and the existing prompt-caching tests
  pass.
- [x] 3.3 Write `scripts/demo_accounts.py`. Check that two runs with `--seed 7 --customer C-0001` print identical
  output, and that a different seed changes it.

## 4. Gateway decision, cache gate and logging

- [x] 4.1 Write `src/tokensaver/classifier/live_data.py` (decision 5): `LiveDataClassifier`, `FailSafeClassifier`,
  `decide()` with its timeout and fail-safe causes, the startup checks, and `live_data_fail_safe_total`. Create the
  one shared encoder in the app lifespan (`Services.encoder` with its lock) and give it to the classifier. Add
  `encoder` and `live_data` parameters to `create_app`. Add these tests and check that they pass:
  - `test_a_question_about_one_customer_s_refund_is_live`;
  - `test_any_live_user_message_makes_the_conversation_live`;
  - `test_threshold_read_from_config`;
  - `test_missing_model_fails_safe`;
  - `test_a_model_trained_on_another_embedding_model_fails_safe`;
  - `test_a_slow_classifier_fails_safe`.
- [x] 4.2 Write `src/tokensaver/cache/` (decision 6): `ResponseCache`, `NullResponseCache` and `CacheGate`. Change
  the proxy flow: decide first; look up and store only for static, non-streaming requests; a hit has route `cache`
  and no provider call. Add `test_live_query_bypasses_cache` and `test_a_static_query_uses_the_response_cache`, and
  check that they and the existing gateway tests pass.
- [x] 4.3 Write migration `0005` (`live_data`, `live_score`, both nullable) and the `UsageRecord`/`UsageRow`
  fields. Add `test_decision_and_score_are_logged`. Check that it passes, and that `make db-migrate` applies `0005`
  and its downgrade removes both columns.
- [x] 4.4 Run the gateway (`make up`, `make run`) with the real model and `EMBEDDING_MODEL` set. Check that:
  - startup logs the model file and the threshold;
  - 50 requests from validation texts give a classification latency with p50 and p95 reported;
  - the decisions for 200 validation queries encoded at runtime match the decisions from their cached vectors;
  - the gateway's resident memory is reported.

  Then stop only the processes started here.
- [x] 4.5 Act on task 4.4's findings (decisions 5 and 12):
  - add `GATEWAY_EMBEDDING_DEVICE` (default `cpu`) for the gateway's encoder;
  - warm the classifier up at startup through the request path;
  - set `HF_HUB_OFFLINE=1` in `make run` only.

  Add `test_the_first_request_after_startup_gets_a_score` and check that it and the existing tests pass. Then run
  the gateway again and check that:
  - the first request after startup is scored;
  - the decisions for the same 200 validation queries, encoded at runtime on the CPU, match those from their cached
    vectors.

  Report the CPU latency and the gateway's memory, then stop only the processes started here.

## 5. Hard cases and the eval

- [x] 5.1 Draft `evals/datasets/live_data_hard_cases.jsonl` (decision 10): about 100 queries, with 40 live/static
  pairs and 20 single queries phrased unlike Bitext. Add a loader that checks the fields, the labels, and that
  each pair has one live and one static half. Check that the loader accepts the file.
- [x] 5.2 Write `scripts/eval_live_data.py` and `make eval-live-data` (decision 10). The script reports live recall,
  precision and counts for Bitext validation and for the hard cases, the threshold used, and every misclassified
  hard case. It applies the 95% hard-case floor only while a review record matches the hard-case file. Add the
  interactive `review --by <name>` subcommand, which refuses when its input is not a terminal. The implementer
  never runs it. Add these tests, which use fakes and a temporary review record, and check that they pass:
  - `test_the_evaluation_reports_both_sets`;
  - `test_hard_cases_are_report_only_until_reviewed`;
  - `test_reviewed_hard_cases_need_95_live_recall`;
  - `test_hard_cases_changed_after_their_review_fail_the_evaluation`;
  - `test_a_review_is_recorded_only_from_a_terminal`.
- [x] 5.3 Run `make eval-live-data` before the review. Check that it passes, states that the hard cases are not yet
  reviewed, and that validation live recall is 99% or more. Report both sets' recall and precision, and the
  misclassified hard cases, so the reviewer sees them while reviewing.
## 6. Rules before the classifier

- [x] 6.1 Add `langdetect` to the main dependencies (`uv add`). Write `src/tokensaver/classifier/rules.py`
  (decision 14):
  - the identifier patterns, with Bitext placeholders ignored;
  - the non-English rule: fixed seed, placeholders removed, firing when the top language has probability 0.9 or
    more and English less than 0.1, or when no language is found.

  Add a table-driven test of the patterns (matches and non-matches), and these tests, which go through the gateway
  with a fake encoder and check that the encoder is not called when a rule fires:
  - `test_an_order_number_makes_a_request_live`;
  - `test_an_email_address_makes_a_request_live`;
  - `test_a_non_english_query_is_live`;
  - `test_a_number_that_is_not_an_identifier_fires_no_rule`;
  - `test_language_detection_is_repeatable`.

  Check that they pass.
- [x] 6.2 Wire the rules into `decide()` (decision 5):
  - reasons `identifier` and `non_english`;
  - the rules in the same worker-thread call as the encode, and in the warm-up;
  - the `live_data_rule_total` counter.

  Write migration `0006` (`live_reason`, nullable) and the `UsageRecord`/`UsageRow` field. Update
  `test_decision_and_score_are_logged`, and add `test_a_rule_decision_is_logged_without_the_identifier`. Check that:
  - all tests pass;
  - `make db-migrate` applies `0006`, and its downgrade removes the column.

  Then run the gateway once. Report the rules' latency and the gateway's memory with langdetect loaded, and stop
  only the processes started here.
- [x] 6.3 Gate the non-English rule on the English vocabulary (decision 14):
  - `tokensaver.classifier.vocabulary` (words, the share, the JSON file) and `build_vocabulary`, which reads only
    `queries_train`: every word of its Bitext rows, plus the words in 20 or more of its Arena rows that langdetect
    calls English;
  - `scripts/build_english_vocabulary.py` and `make data-live-vocabulary`;
  - `LIVE_DATA_VOCABULARY`, and the fail-safe causes `vocabulary_missing` and `vocabulary_invalid`;
  - the synthetic generation and the eval read the same file.

  Add these tests and check that they and the existing tests pass:
  - `test_an_english_query_langdetect_misreads_fires_no_rule`;
  - `test_the_english_vocabulary_is_built_only_from_train_queries`;
  - `test_a_missing_english_vocabulary_fails_safe`.

  Run `make data-live-vocabulary` twice, and check that both runs write byte-identical files. Report the rule's
  false-fire rate on Bitext validation, its non-English catches on the dev set and on the 20 non-English probes
  (8 first, 12 added for the Arena cut-off), and update decision 14.

## 7. Synthetic query-level data and retraining

- [x] 7.1 Write `config/live_data_synthetic_categories.yaml` from decision 15's category list as approved, and
  `scripts/generate_live_data_synthetic.py` with `make data-live-synthetic`:
  - generation through the `Provider`, cached in `data/llm_cache/`;
  - the filters, with drops counted by reason;
  - embedding, the cluster split, the data card and the spot-check sample;
  - after the first run (decision 15's revision): the stricter static prompt, the `personal` drop and the
    question-frame exemption for the flag;
  - after the spot-check (7.3): the reviewer's removals from `config/live_data_synthetic_review.yaml`, recorded in
    the data card, and stripping speaker labels such as "Customer 3:";
  - after the first training run (7.5): how-to frames exempt from the `personal` drop (state frames not), and the
    live category `my_account_state`, limited to three styles;
  - after the second training run (7.5): the narrowed "can I" exemption, the reviewer's relabels from the review
    file, and label conflicts that keep the live query;
  - after run D (8.2): the account boundary (account-access troubleshooting and address changes static, account
    state and own data live), listed in the data card, and relabels that override the personal and language
    filters.

  Add these tests, with a fake generator and a fake encoder, and check that they pass:
  - `test_synthetic_queries_take_their_category_s_label`;
  - `test_a_synthetic_query_a_rule_or_a_dev_hard_case_would_catch_is_dropped`;
  - `test_a_synthetic_query_that_near_duplicates_a_held_out_query_is_dropped`;
  - `test_near_duplicate_synthetic_queries_share_a_split`;
  - `test_generation_is_repeated_from_its_cache`;
  - `test_the_spot_check_sample_is_stratified_by_category`;
  - `test_static_queries_that_sound_personal_are_listed_first`;
  - `test_a_static_query_that_sounds_personal_is_dropped`;
  - `test_a_question_frame_is_not_flagged`;
  - `test_a_query_the_reviewer_removed_stays_removed`;
  - `test_speaker_prefixes_are_stripped`;
  - `test_a_how_to_question_with_a_personal_pattern_is_kept`;
  - `test_a_state_question_with_a_personal_pattern_is_dropped`;
  - `test_the_can_i_exemption_is_narrowed` and `test_a_can_i_question_about_the_asker_s_own_order_is_dropped`;
  - `test_a_label_conflict_keeps_the_live_query`;
  - `test_a_query_the_reviewer_relabelled_takes_its_new_label`;
  - `test_account_access_troubleshooting_is_static`, `test_changing_a_delivery_address_is_static`,
    `test_a_question_about_an_account_s_current_state_stays_live` and `test_the_account_boundary`;
  - `test_a_relabelled_query_is_never_dropped_by_the_personal_or_language_filters`.
- [x] 7.2 With the gateway stopped, run `make data-live-synthetic`. Check that it exits 0, and that a second run
  calls no model and writes byte-identical files. Report:
  - the counts by category, label and split;
  - the drops by reason;
  - the run time and peak memory.

  After 6.3 and the revision in 7.1, run it again: only the 50 static calls reach the model. Report the same, plus
  the number of flagged static queries. After the vocabulary gains the Arena words, run it once more (no model
  calls) and report the same. After the spot-check, run it twice more (no model calls, byte-identical) and check
  that the removed queries are gone and the other reviewed ids are unchanged. After the how-to exemption and
  `my_account_state`, run it twice more (3 model calls, then none) and report the same. After the narrowed "can I",
  the relabels and the label-conflict change, run it twice more (no model calls, byte-identical), check that "Can I
  cancel my order." is back as live and the relabelled queries are static, and report the same. After the account
  boundary and the relabel override, run it twice more (no model calls, byte-identical), check that syn-00056 and
  syn-00238 are back as static and the card lists the boundary relabels, and report the same.
- [x] 7.3 (Reviewer only.) The reviewer reads `data/synthetic/spot_check.md`: the flagged static queries first,
  then the stratified sample of 5 per category. They then approve the data or say what to change. The implementer never ticks this task, and does not run 7.5 before the approval.
- [x] 7.4 Extend training (decisions 2–4):
  - the synthetic rows;
  - the grid of C and synthetic weight;
  - the per-part threshold;
  - the new `trained_on` and `metrics` fields.

  Update `test_classifier_trained_only_on_train_validation`, so that it uses a synthetic file and makes the dev and
  test hard-case files unreadable, and `test_the_threshold_keeps_99_live_recall_on_validation`. Add
  `test_the_stricter_validation_part_sets_the_threshold`. Check that they pass.

  After the second training run (decision 3's revision): the threshold is the Bitext part's, the model file lists
  the synthetic validation misses, and training accepts rows the review file relabels. Replace
  `test_the_stricter_validation_part_sets_the_threshold` with `test_the_threshold_is_chosen_on_bitext_validation`,
  add `test_a_synthetic_row_the_reviewer_relabelled_is_accepted`, and check that they pass. After the account
  boundary, training also accepts rows it relabels: add
  `test_a_synthetic_row_the_account_boundary_relabelled_is_accepted`. After run F (decision 3, "Choosing the
  setting"): the grid setting is chosen by Bitext validation precision at its 99%-recall threshold, ties within
  0.005 by synthetic recall, then the lower weight, and the model file lists every setting. Add
  `test_the_setting_with_the_highest_bitext_precision_is_chosen`,
  `test_a_precision_tie_is_broken_by_synthetic_recall_then_synthetic_weight` and
  `test_every_grid_setting_is_reported_at_its_operating_point`. After run G (decision 3's final rule): among
  settings that pass every recall gate on validation, the highest Bitext precision, ties by the lower weight; if
  none passes, the highest synthetic recall, with the failure recorded. Replace the first two tests with
  `test_the_passing_setting_with_the_highest_bitext_precision_is_chosen`,
  `test_a_precision_tie_among_passing_settings_is_broken_by_lower_synthetic_weight` and
  `test_if_no_setting_passes_the_highest_synthetic_recall_is_chosen`.
- [x] 7.5 After 7.3, run `make train-live-data` twice. Check that it exits 0 and that both runs write byte-identical
  files. Report:
  - the chosen C, synthetic weight and threshold;
  - each validation part's live recall and precision;
  - the Arena validation live share.

  After the how-to exemption and `my_account_state` (7.1, 7.2), train again, twice, with decision 3 unchanged, and
  report next to the first run. After decision 3's revision and the data fixes, train again, twice, and report
  next to the first two runs. After the reviewer's further relabels (run D), and again after the account boundary (run E), train once
  more and report the same. Run F (after the relabel of syn-00245), run G and run H (after each change to the
  setting choice) each ran twice and wrote byte-identical files; report every grid setting for runs G and H.

## 8. Dev and test hard cases

- [x] 8.1 Rename the hard cases to `evals/datasets/live_data_hard_cases_dev.jsonl` (decision 16). Update the eval
  (decision 10):
  - Bitext validation, synthetic validation, dev and test sets;
  - the rules' firing rates, and the classifier alone on the validation parts;
  - the review and the 95% gate for the test set only;
  - test misses named only by id;
  - the leakage check;
  - "no test set yet".

  Rename `test_the_evaluation_reports_both_sets` to `test_the_evaluation_reports_every_set`, move the review tests
  to the test set, and add:
  - `test_the_evaluation_runs_without_a_test_set`;
  - `test_misclassified_test_cases_are_named_only_by_id`;
  - `test_dev_hard_cases_are_never_gated`;
  - `test_a_test_case_that_near_duplicates_training_data_fails_the_evaluation`.

  Check that they pass.

  After decision 3's revision: the 97% gate on synthetic validation, with its misses listed by id. Add
  `test_synthetic_validation_below_97_live_recall_fails_the_evaluation` and
  `test_synthetic_validation_is_gated_at_97_live_recall`, and check that they pass.
- [x] 8.2 After 7.5, run `make eval-live-data`. Check that it passes. Report, for each set:
  - live recall and precision;
  - the rules' firing rates;
  - the misclassified dev cases.

  After each retraining in 7.5, run it again and report next to the earlier runs: Bitext validation precision and
  recall, synthetic validation recall and its misses by id, dev recall and misses, and the Arena validation live
  share. (Run H, with decision 3's final setting choice, passes: 99.0% on Bitext validation and 99.0% on synthetic
  validation.)
- [x] 8.3 (Reviewer only, in a fresh session that has never seen the dev set.) The reviewer writes
  `evals/datasets/live_data_hard_cases_test.jsonl`: about 100 cases in the dev set's format, with pairs and singles.
  They then record its review in their own terminal with
  `uv run python scripts/eval_live_data.py review --by <name>`. The implementer never ticks this task, never opens
  the test file, never runs the command and never writes the review file.
- [x] 8.4 After 8.3, run `make eval-live-data`. Check that it applies the 95% floor to the test set and passes, and
  report the test live recall. If it fails, stop and report the misses by id. Change no rules, data, threshold or
  hard cases in response.
  (Passed on 2026-12-26: test decision live recall 98.0%, 49 of 50; precision 59.8%. Two earlier runs failed only
  the leakage check, ht-071 against syn-00369; the reviewer reworded ht-071 and re-recorded the review. Nothing
  else changed.)

## 9. Done

- [x] 9.1 Tests pass: `make test`. (2026-12-26: 468 passed, database and Redis tests included; 1 Ollama test
  deselected by default.)
- [x] 9.2 `make lint` passes.
- [x] 9.3 The evals for this change pass: `make eval-live-data` reports, at the threshold in use:
  - classifier live recall of 99% or more on Bitext validation and 97% or more on synthetic validation (run H:
    99.0% and 99.0%);
  - with the reviewed test set (after 8.3 and 8.4), decision live recall of 95% or more on it.

  It writes `evals/reports/live_data.md` (decision 10). Ticked once the test set passes too.
  (2026-12-26, exit 0: Bitext validation 99.0%, synthetic validation 99.0% at threshold 0.2111; test hard cases
  98.0% live recall, 59.8% precision.)
- [x] 9.4 Docs updated:
  - README:
    - a "Live-data bypass" section covering the labels, the rules, the synthetic data, the threshold, the
      fail-safe rule, the response-cache gate, the customer-data rule, the mock account service, the dev and test
      hard cases, and `make data-live-vocabulary` / `make data-live-synthetic` / `make train-live-data` /
      `make eval-live-data`;
    - the `LIVE_DATA_*` and `EMBEDDING_*` rows in the configuration table;
    - `make run` sets `HF_HUB_OFFLINE=1` for the gateway, so the embedding model must already be downloaded
      (`make data` does this);
  - CLAUDE.md:
    - the "Live data" decision points to `config/live_data_intents.yaml` and the rules, instead of "confirm the
      exact intent list";
    - add the rule that customer-specific data always goes after the cacheable prefix, and that live requests
      never touch a response cache;
    - add, next to the `okf verify` rule:
      - never run `scripts/eval_live_data.py review`, and never write `live_data_hard_cases_test.review.json`;
      - never open or edit `evals/datasets/live_data_hard_cases_test.jsonl`, and change nothing in response to its
        results;
      - only the reviewer does these, in their own terminal;
    - check that the shared-encoder rule under Machine limits still matches the code;
    - under Evals and data hygiene, name the one exception to "test splits are read only by `make final-eval`":
      the synthetic generation looks up the cached vectors of `queries_test` and `replay_test` to drop
      near-duplicates, and records counts only;
    - add `make data-live-vocabulary`, `make data-live-synthetic`, `make train-live-data` and
      `make eval-live-data` to Commands;
  - `.env.example`: `LIVE_DATA_MODEL`, `LIVE_DATA_VOCABULARY`, `LIVE_DATA_THRESHOLD` (commented out),
    `LIVE_DATA_TIMEOUT_S` and `GATEWAY_EMBEDDING_DEVICE`;
  - the README's Datasets section links the synthetic data card, `data/synthetic/README.md` (`data/README.md` is
    generated by the split step and not edited by hand).

## Workflow follow-up

- The intent mapping (design decision 1) was approved in review: 9 live, 18 static.
- Commit with the change:
  - `models/live_data/classifier.json` and `models/live_data/english_vocabulary.json`;
  - `config/live_data_synthetic_categories.yaml` and `data/synthetic/`;
  - `evals/datasets/live_data_hard_cases_dev.jsonl`;
  - `evals/reports/live_data.md`.

  The test hard cases and their review record are the reviewer's to commit.
- Verify, then archive with `openspec-archive-change add-live-data-bypass`.
- Roadmap, `add-guardrails`: requests for someone else's data (another person's orders or account) are refused,
  not answered. This change only makes them live (the `someone_elses_data` category), so they are never cached.
- Roadmap: propose `improve-live-data-classifier`. It is not a prerequisite of `add-semantic-cache` (v1 passes
  every recall gate, so its low precision is a cost issue, not a safety issue), but it must land before
  `add-eval-suite` and `make final-eval` (design.md, "Known limitations"). It is measured by the response-cache hit
  rate and the projected cost at Claude list prices, before and after. It fine-tunes bge-small or MiniLM with a classification head in a Colab notebook (no local
  fine-tuning), keeps the training logic as a script in `scripts/`, and saves the model to `models/`. Its gates:
  the same as this change (99% live recall on Bitext validation, 97% on synthetic validation, 95% on the reviewed
  test hard cases), plus Bitext validation precision of 80% or more and an Arena validation live share below 25%.
  It uses the same operating-point selection (design decision 3, "Choosing the setting"): each candidate is
  measured at its own threshold for 99% live recall on Bitext validation, and among candidates that pass every recall gate, the one with the highest Bitext precision
  there is chosen, not the one with the best average precision.
- Roadmap: propose `add-live-account-context` next. For live requests, it fetches the customer's records from the
  mock account service and adds them to the prompt after the cacheable prefix. Its open question: how the customer
  id is trusted (a header set by the tenant's backend, never by the end user).
