# Tasks

## 1. Labels, settings and dependencies

- [ ] 1.1 Write `config/live_data_intents.yaml` with the mapping of design decision 1 as approved in review (9 live,
  18 static, a `reason` for each ambiguous intent). Add a loader that checks the file names exactly the 27
  intents of the prepared Bitext data, each once. Check: the loader accepts the file, and it names the intent in
  its error for a missing, duplicated or unknown one.
- [ ] 1.2 Move `sentence-transformers` to the main dependencies and add `scikit-learn` to the dev group
  (`uv add`). Check that `uv.lock` updates and `make lint` passes.
- [ ] 1.3 Add `embedding_model`, `embedding_device`, `live_data_model`, `live_data_threshold` (in [0, 1]) and
  `live_data_timeout_s` (greater than 0) to `Settings` (decision 11). Add `test_a_threshold_outside_0_to_1_is_refused`
  and check that it passes and the existing settings tests still pass.

## 2. Training and threshold

- [ ] 2.1 Write `src/tokensaver/classifier/model.py`:
  - reading and writing the JSON model file of decision 4;
  - numpy scoring;
  - the threshold choice of decision 3.

  Add `test_the_threshold_keeps_99_live_recall_on_validation`, and check that it passes.
- [ ] 2.2 Write `scripts/train_live_data.py` and `make train-live-data` (decision 2). The script reads only the two
  split files, checks every row against the manifest, reads cached vectors, and picks C on validation. Add
  `test_an_unlabelled_intent_stops_training` and `test_classifier_trained_only_on_train_validation`. The second
  test uses a synthetic data directory whose test, replay and hard-case files are unreadable. Check that both pass.
- [ ] 2.3 Run `make train-live-data` on the real data. Check that:
  - it exits 0 and writes `models/live_data/classifier.json`;
  - a second run writes a byte-identical file.

  Report the chosen C, the threshold, validation live recall and precision, and the Arena validation live share.

## 3. Mock account service and the customer-data slot

- [ ] 3.1 Write `src/tokensaver/accounts/` (decision 8): the record dataclasses, the `AccountService` protocol,
  `MockAccountService` (generated with `random()` only, made-up names, `@example.com` emails), and
  `render_customer_block`. Add these tests and check that they pass:
  - `test_mock_service_returns_seeded_data_deterministically`;
  - `test_seeded_data_holds_no_real_customer_data`;
  - `test_records_belong_to_their_customer`;
  - `test_an_unknown_id_is_not_found`.
- [ ] 3.2 Add `customer_block` to `build_layout` (decision 7). Add
  `test_customer_data_does_not_change_the_prefix_hash`, and check that it and the existing prompt-caching tests
  pass.
- [ ] 3.3 Write `scripts/demo_accounts.py`. Check that two runs with `--seed 7 --customer C-0001` print identical
  output, and that a different seed changes it.

## 4. Gateway decision, cache gate and logging

- [ ] 4.1 Write `src/tokensaver/classifier/live_data.py` (decision 5): `LiveDataClassifier`, `FailSafeClassifier`,
  `decide()` with its timeout and fail-safe causes, the startup checks, and `live_data_fail_safe_total`. Create the
  one shared encoder in the app lifespan (`Services.encoder` with its lock) and give it to the classifier. Add
  `encoder` and `live_data` parameters to `create_app`. Add these tests and check that they pass:
  - `test_a_question_about_one_customer_s_refund_is_live`;
  - `test_any_live_user_message_makes_the_conversation_live`;
  - `test_threshold_read_from_config`;
  - `test_missing_model_fails_safe`;
  - `test_a_model_trained_on_another_embedding_model_fails_safe`;
  - `test_a_slow_classifier_fails_safe`.
- [ ] 4.2 Write `src/tokensaver/cache/` (decision 6): `ResponseCache`, `NullResponseCache` and `CacheGate`. Change
  the proxy flow: decide first; look up and store only for static, non-streaming requests; a hit has route `cache`
  and no provider call. Add `test_live_query_bypasses_cache` and `test_a_static_query_uses_the_response_cache`, and
  check that they and the existing gateway tests pass.
- [ ] 4.3 Write migration `0005` (`live_data`, `live_score`, both nullable) and the `UsageRecord`/`UsageRow`
  fields. Add `test_decision_and_score_are_logged`. Check that it passes, and that `make db-migrate` applies `0005`
  and its downgrade removes both columns.
- [ ] 4.4 Run the gateway (`make up`, `make run`) with the real model and `EMBEDDING_MODEL` set. Check that:
  - startup logs the model file and the threshold;
  - 50 requests from validation texts give a classification latency with p50 and p95 reported;
  - the decisions for 200 validation queries encoded at runtime match the decisions from their cached vectors;
  - the gateway's resident memory is reported.

  Then stop only the processes started here.

## 5. Hard cases and the eval

- [ ] 5.1 Draft `evals/datasets/live_data_hard_cases.jsonl` (decision 10): about 100 queries, with 40 live/static
  pairs and 20 single queries phrased unlike Bitext. Add a loader that checks the fields, the labels, and that
  each pair has one live and one static half. Check that the loader accepts the file.
- [ ] 5.2 Write `scripts/eval_live_data.py` and `make eval-live-data` (decision 10). The script reports live recall,
  precision and counts for Bitext validation and for the hard cases, the threshold used, and every misclassified
  hard case. It applies the 95% hard-case floor only while a review record matches the hard-case file. Add the
  interactive `review --by <name>` subcommand, which refuses when its input is not a terminal. The implementer
  never runs it. Add these tests, which use fakes and a temporary review record, and check that they pass:
  - `test_the_evaluation_reports_both_sets`;
  - `test_hard_cases_are_report_only_until_reviewed`;
  - `test_reviewed_hard_cases_need_95_live_recall`;
  - `test_hard_cases_changed_after_their_review_fail_the_evaluation`;
  - `test_a_review_is_recorded_only_from_a_terminal`.
- [ ] 5.3 Run `make eval-live-data` before the review. Check that it passes, states that the hard cases are not yet
  reviewed, and that validation live recall is 99% or more. Report both sets' recall and precision, and the
  misclassified hard cases, so the reviewer sees them while reviewing.
- [ ] 5.4 (Reviewer only.) The reviewer reads every hard case, corrects labels, texts or notes as needed, then
  records the review in their own terminal with `uv run python scripts/eval_live_data.py review --by <name>`. The
  implementer never ticks this task, never runs the command and never writes the review file.
- [ ] 5.5 After 5.4, run `make eval-live-data` again. Check that it applies the 95% floor and passes, and report
  the hard-case live recall. If it fails, stop and report the misses; do not change the hard cases or the review.

## 6. Done

- [ ] 6.1 Tests pass: `make test`.
- [ ] 6.2 `make lint` passes.
- [ ] 6.3 The evals for this change pass: `make eval-live-data` reports validation live recall of 99% or more at
  the threshold in use and, with the reviewed hard cases, hard-case live recall of 95% or more. It writes
  `evals/reports/live_data.md` (decision 10).
- [ ] 6.4 Docs updated:
  - README:
    - a "Live-data bypass" section covering the labels, the threshold, the fail-safe rule, the response-cache gate,
      the customer-data rule, the mock account service, and `make train-live-data` / `make eval-live-data`;
    - the `LIVE_DATA_*` and `EMBEDDING_*` rows in the configuration table;
  - CLAUDE.md:
    - the "Live data" decision points to `config/live_data_intents.yaml` instead of "confirm the exact intent list";
    - add the rule that customer-specific data always goes after the cacheable prefix, and that live requests
      never touch a response cache;
    - add, next to the `okf verify` rule: never run `scripts/eval_live_data.py review` and never write
      `evals/datasets/live_data_hard_cases.review.json`; only the reviewer does, in their own terminal;
    - check that the shared-encoder rule under Machine limits (added at review) still matches the code;
    - add `make train-live-data` and `make eval-live-data` to Commands;
  - `.env.example`: `LIVE_DATA_MODEL`, `LIVE_DATA_THRESHOLD` (commented out) and `LIVE_DATA_TIMEOUT_S`.

## Workflow follow-up

- The intent mapping (design decision 1) was approved in review: 9 live, 18 static.
- Commit `models/live_data/classifier.json`, `evals/datasets/live_data_hard_cases.jsonl` and
  `evals/reports/live_data.md` with the change.
- Verify, then archive with `openspec-archive-change add-live-data-bypass`.
- Roadmap: propose `add-live-account-context` next. For live requests, it fetches the customer's records from the
  mock account service and adds them to the prompt after the cacheable prefix. Its open question: how the customer
  id is trusted (a header set by the tenant's backend, never by the end user).
