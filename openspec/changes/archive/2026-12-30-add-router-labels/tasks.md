# Tasks

## 1. The query pool (Mac)

- [x] 1.1 Write `config/router_labelling.yaml` (Bitext system prompt, judge prompt, judge commit, generation settings,
  seeds) and its loader. Check: a missing key is refused with an error naming it, and the pinned judge commit exists on
  Hugging Face and downloads without a login.
- [x] 1.2 Name the second test-split exception in `CLAUDE.md` and `openspec/config.yaml`: this change may export and label
  test queries but evaluates nothing on them, and only the router report of `add-model-router` reads the labels, once. Check: both files state the same rule, and neither loosens the replay rule.
- [x] 1.3 Write `src/tokensaver/router/pool.py`, `scripts/export_router_pool.py` and `make router-pool` (decisions 1, 2
  and 4). Add these tests, with a fake Ollama, and check that they pass:
  - `test_the_pool_has_the_requested_mix`
  - `test_an_intent_with_few_clusters_gives_what_it_has`
  - `test_the_pool_export_is_reproducible`
  - `test_the_pool_never_holds_a_replay_query`
  - `test_a_live_question_is_labelled_with_the_gateway_s_instruction`
  - `test_questions_the_gateway_answers_itself_are_left_out`
  - `test_a_model_that_is_not_pulled_stops_the_export`
- [x] 1.4 Run `make router-pool`. Check that it writes 2,000 rows, and report the counts per split, source, intent and
  live decision, the number left out, and both digests.

## 2. Answers and judging (Colab)

- [x] 2.1 Write the model-free part of `scripts/judge_and_label.py` (decisions 3, 5 and 6): keys, part files, answer
  order, judge prompt, verdict parsing and the results file. Add these tests, with fake models, and check that they pass:
  - `test_labelling_settings_travel_with_the_pool`
  - `test_the_judge_never_learns_which_model_answered`
  - `test_the_answer_order_is_random_and_reproducible`
  - `test_both_raw_verdicts_are_saved_and_no_label`
  - `test_an_interrupted_run_loses_at_most_200_rows`
  - `test_a_half_written_checkpoint_is_ignored`
  - `test_a_changed_prompt_is_generated_again`
  - `test_the_results_hold_answers_raw_verdicts_seeds_and_digests`
- [x] 2.2 Add the Ollama client with its digest check, the 4-bit judge and a `--limit` option (decisions 4 and 5). Add
  `test_a_different_model_digest_stops_labelling`. Check that it passes and that no test imports torch.
- [x] 2.3 Write `notebooks/judge_and_label.ipynb`: check the GPU, mount Drive, install the pool's Ollama version, pull the
  tags, run the script, and show progress without any label. Add the upload and resume steps to the README. Check: the
  notebook is valid JSON and names no model.
- [x] 2.4 **Reviewer, in Colab:** run with `--limit 40`. Check that the digests match and all stages finish. Note the time
  per stage and the peak GPU memory. If the full run would need more than two or three free sessions, stop and revisit
  decisions 4 and 5.
- [x] 2.5 Act on the 40-row trial: load the judge once for both passes and wait for Ollama to unload; deal the pool out so that every split and source is spread evenly; change the
  label rule to "0 only when both verdicts prefer large"; add judge prompt `v2`. Add these tests and check that they
  pass:
  - `test_the_judge_is_loaded_once_for_both_passes`
  - `test_ollama_is_unloaded_before_the_judge`
  - `test_a_model_that_stays_loaded_stops_the_run`
  - `test_a_trial_sees_the_pool_s_own_mix`
  - `test_another_judge_prompt_reuses_the_saved_answers`
  - `test_an_unknown_judge_prompt_stops_the_run`
  - `test_the_full_run_uses_the_judge_that_passed_the_gate`
- [x] 2.6 Add the trust gate, before the 120-row trial: `src/tokensaver/router/gate.py`, its use in
  `scripts/compare_judge_prompts.py` and the check in the import. Add these tests and check that they pass:
  - `test_an_invalid_verdict_counts_against_the_prompt`
  - `test_the_trial_is_scored_without_its_test_rows`
  - `test_an_unfinished_trial_sheet_passes_no_prompt`
  - `test_labels_of_a_prompt_that_has_not_passed_are_refused`
  - `test_the_trial_sheet_holds_no_seen_or_test_row`
- [x] 2.7 **Reviewer, in Colab:** run the 120-row trial with both judge prompts and the memory check. Report the time per
  stage, the new peak memory and the `ollama ps` lines. Copy `trial/results_v1.parquet`, `trial/results_v2.parquet` and
  `trial/parts/` to `data/raw/router/trial/`.
- [x] 2.8 Run `make router-judge-trial-export`, get 30 blind verdicts and score both prompts. Result: neither passed
  (`v1` 42.2% inconsistent and 60.0% agreement, `v2` 49.0% and 46.7%). The verdicts were made by Claude.
- [x] 2.9 Add the methods `rubric` and `probabilities` (decision 9), the second stage of the gate and
  `make router-human-sheet`; name the first figure "agreement with a Claude reference"; split a batch that does not fit on
  the GPU. Export the pool again and check that its rows, order and messages are unchanged. Add these tests and check that
  they pass:
  - `test_bitext_rows_carry_the_dataset_s_reference_answer`
  - `test_the_rubric_judge_sees_one_answer_and_the_reference`
  - `test_the_small_answer_must_pass_what_the_large_one_passes`
  - `test_the_repeat_rows_are_graded_twice`
  - `test_only_a_clear_averaged_preference_for_large_gives_label_0`
  - `test_probabilities_are_not_read_from_saved_words`
  - `test_labels_of_both_new_methods_are_imported_and_reported`
  - `test_a_batch_that_does_not_fit_is_split`
  - `test_a_rubric_judge_must_repeat_its_grades`
  - `test_averaged_orders_have_no_inconsistency_limit`
- [x] 2.10 **Reviewer, in Colab:** run both methods on the 120 trial answers. Check that no answer is generated again.
  Copy `trial/results_rubric.parquet` and `trial/results_probabilities.parquet` to `data/raw/router/trial/`.
- [x] 2.11 **Reviewer only:** fill in and review the 50 verdicts of `evals/datasets/router_human_labels.csv`, then
  say so. Nothing is computed on them before that. Confirmed on 2026-12-29; how they were made is in design decision 13.
- [x] 2.12 Run `make router-judge-trial-score` and report every figure, with the best constant answer next to them. Result:
  no judge passed. `rubric` 60.0%, `probabilities` 53.3%; always "small is as good" 66.7% (design decision 10).
- [x] 2.13 Add the last attempt (decision 11): check the 14B judge's id, licence and size; add `rubric-14b` and
  `probabilities-14b`, the new gate, `make router-judge-final-gate` and the notebook cells; update the judge rule in
  `CLAUDE.md`. Export the pool again and check that its rows are unchanged. Add these tests and check that they pass:
  - `test_the_last_attempt_changes_the_model_only`
  - `test_a_candidate_must_be_a_known_judge`
  - `test_a_judge_published_in_4_bit_is_loaded_as_it_is`
  - `test_a_one_word_judge_is_stable_up_to_the_limit`
  - `test_the_reference_only_chooses_between_the_candidates`
  - `test_judges_below_the_constant_answer_are_reported`
  - `test_no_stable_candidate_stops_the_change`
  - `test_a_candidate_without_results_is_pending`
  - `test_the_final_gate_needs_all_three_conditions`
  - `test_the_reviewer_s_verdicts_wait_for_the_reviewer`
  - `test_the_final_gate_is_used_once_and_for_the_chosen_judge`
  - `test_a_judge_that_passes_the_final_gate_may_label`
- [x] 2.18 Fix the setup failure of the first 14B trial (no judgements made): pin the helper packages in the notebook's
  install cell and check the imports there. Add `test_the_judge_packages_are_checked_before_any_download` and check that
  it passes.
- [x] 2.14 **Reviewer, in Colab:** run both 14B judges on the 120 trial answers. Check that no answer is generated again, and
  note the peak memory. Copy `trial/results_rubric-14b.parquet` and `trial/results_probabilities-14b.parquet` to
  `data/raw/router/trial/`.
- [x] 2.15 Run `make router-judge-trial-score` and report which judge is chosen, with every figure. Result:
  `probabilities-14b` (16 of 30); `rubric-14b` was not stable (25 of 30 graded the same twice).
- [x] 2.16 After the reviewer's confirmation of task 2.11, and not before: run `make router-judge-final-gate REVIEWED=yes`,
  once. If it fails, stop and propose decision 12. If it passes, set `judge_prompt` and export the pool again.
  Result: passed, 35 of 50, constant answer 28 of 50, kappa 0.42 (design decision 14).
- [x] 2.19 Confirm that the results and the import keep the raw probabilities of both orders. They already did; add
  `test_the_labels_keep_the_raw_probabilities_of_both_orders` and check that it passes.
- [x] 2.17 **Reviewer, in Colab:** run all 2,000 rows with the chosen judge, continuing from the 120 trial rows saved in an
  earlier session. Copy the results and part files to `data/raw/router/`. The run was not disconnected partway through, so
  resuming after a mid-run disconnect is covered only by `test_an_interrupted_run_loses_at_most_200_rows`.
  Result: all rows judged in both orders, 2 h 16 min, peak 14,899 MiB.

## 3. Import (Mac)

- [x] 3.1 Write `src/tokensaver/router/labels.py`, `scripts/import_labels.py` and `make router-import` (decisions 6 and 7),
  including the blind sheet. Add these tests and check that they pass:
  - `test_small_is_not_as_good_only_when_both_verdicts_prefer_large`
  - `test_agreeing_verdicts_for_small_or_tie_mean_small_is_as_good`
  - `test_verdicts_that_differ_count_as_a_tie`
  - `test_an_invalid_verdict_gives_no_label`
  - `test_rows_the_reviewer_has_already_seen_are_left_out`
  - `test_labels_are_derived_at_import_from_the_raw_verdicts`
  - `test_valid_results_are_imported`
  - `test_results_that_fail_validation_are_refused`
  - `test_imported_responses_are_in_the_response_cache`
  - `test_a_sheet_with_human_verdicts_is_never_overwritten`
- [x] 3.2 Write `scripts/report_router_labels.py` and `make router-label-report`. Add these tests and check that they pass:
  - `test_the_report_describes_the_labels`
  - `test_a_judge_that_always_picks_a_is_reported_as_fully_biased`
  - `test_agreement_with_the_reviewer_is_reported`
  - `test_missing_human_verdicts_are_reported_as_pending`
  - `test_no_output_reveals_a_test_label`
- [x] 3.3 Run `make router-import` on the real results. Check that it exits 0 and that both labels files hold the digests
  from task 1.4. The sealed test file was not opened for this: the import checks the results' digests against the pool's before
  it writes both files, and `test_valid_results_are_imported` checks both.
- [x] 3.4 Add to `CLAUDE.md` that no tool writes verdicts in `evals/datasets/router_human_labels.csv`.
- [x] 3.5 Run `make router-label-report`. Report the label shares, the judge's own figures and the human agreement. If over
  90% or under 10% of labels are 1, or agreement looks poor, the reviewer decides before `add-model-router`.
  Result (train and validation): label 1 for 62.3% (1,059 of 1,700), no invalid rows, 35 of 50 agreement with the reviewer
  (model-assisted).

## 4. Done

- [x] 4.1 Tests pass (`make test`).
- [x] 4.2 `make lint` passes.
- [x] 4.3 The evals for this change pass: `make router-label-report` exits 0 with no figure pending.
- [x] 4.4 Docs updated: `README.md` (the labelling steps and results), `CLAUDE.md` (commands), `.env.example` (the comment
  on `SMALL_MODEL`, which is now read; `JUDGE_MODEL` is gone).

## Workflow follow-up

- Human review of this proposal, then `openspec-apply-change add-router-labels`.
- Archive once every task is checked and `openspec validate add-router-labels --strict` passes.
- Then propose `add-model-router`, starting from `followup-add-model-router.md`.
