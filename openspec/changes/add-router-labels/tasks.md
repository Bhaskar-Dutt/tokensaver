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
- [ ] 2.4 **Reviewer, in Colab:** run with `--limit 40`. Check that the digests match and all stages finish. Note the time
  per stage and the peak GPU memory. If the full run would need more than two or three free sessions, stop and revisit
  decisions 4 and 5.
- [ ] 2.5 **Reviewer, in Colab:** disconnect once during the full run and start it again. Check that it continues from the
  last part file. When all 2,000 rows are done, copy the results and part files to `data/raw/router/`.

## 3. Import (Mac)

- [x] 3.1 Write `src/tokensaver/router/labels.py`, `scripts/import_labels.py` and `make router-import` (decisions 6 and 7),
  including the blind sheet. Add these tests and check that they pass:
  - `test_small_is_as_good_when_no_verdict_prefers_large`
  - `test_any_verdict_for_large_means_small_is_not_as_good`
  - `test_an_invalid_verdict_gives_no_label`
  - `test_labels_are_derived_at_import_from_the_raw_verdicts`
  - `test_valid_results_are_imported`
  - `test_results_that_fail_validation_are_refused`
  - `test_imported_responses_are_in_the_response_cache`
  - `test_the_sheet_holds_no_test_row`
  - `test_a_sheet_with_human_verdicts_is_never_overwritten`
- [x] 3.2 Write `scripts/report_router_labels.py` and `make router-label-report`. Add these tests and check that they pass:
  - `test_the_report_describes_the_labels`
  - `test_a_judge_that_always_picks_a_is_reported_as_fully_biased`
  - `test_agreement_with_the_reviewer_is_reported`
  - `test_missing_human_verdicts_are_reported_as_pending`
  - `test_no_output_reveals_a_test_label`
- [ ] 3.3 Run `make router-import` on the real results. Check that it exits 0 and that both labels files hold the digests
  from task 1.4.
- [ ] 3.4 Add to `CLAUDE.md` that no tool writes verdicts in `evals/datasets/router_human_labels.csv`. **Reviewer only:**
  then fill in the 50 verdicts. Check: none is empty.
- [ ] 3.5 Run `make router-label-report`. Report the label shares, the disagreement rate and the human agreement. If over
  90% or under 10% of labels are 1, or agreement looks poor, the reviewer decides before `add-model-router`.

## 4. Done

- [ ] 4.1 Tests pass (`make test`).
- [ ] 4.2 `make lint` passes.
- [ ] 4.3 The evals for this change pass: `make router-label-report` exits 0 with no figure pending.
- [ ] 4.4 Docs updated: `README.md` (the labelling steps and results), `CLAUDE.md` (commands), `.env.example` (the comments
  on `SMALL_MODEL` and `JUDGE_MODEL`, which are now read).

## Workflow follow-up

- Human review of this proposal, then `openspec-apply-change add-router-labels`.
- Archive once every task is checked and `openspec validate add-router-labels --strict` passes.
- Then propose `add-model-router`, starting from `followup-add-model-router.md`.
