# Design

## Context

See proposal.md for the motivation. What shapes the approach:

- Without a customer, `plan_live_answer` sends a live question to the model with `NO_ACCOUNT_FACTS_INSTRUCTION`, or
  answers "please sign in" itself when the question names an id.
- The live-data classifier calls 56% of Bitext train and 61% of Bitext validation queries live, and about half of Arena
  (measured with the committed model, rules included). Half the labels therefore depend on that instruction.
- Every split query already has a cached embedding, so the live decision needs no model load.
- Local Ollama is 0.40.22. `llama3.2:1b` is Q8_0 (digest `baf6a787fdff...`), `llama3.2:3b` Q4_K_M (`a80c4f17acd5...`).
- The pool file is not in git, so it reaches Colab through Google Drive. The script goes the same way, so the notebook
  needs no clone.

## Goals / Non-Goals

**Goals:** labels made with the gateway's own models and prompts, that can be rebuilt, checked and resumed.

**Non-Goals:** any routing decision, and speed beyond fitting in free Colab sessions.

## Decisions

### 1. The pool
| Split | Bitext | Arena | Total |
|---|---|---|---|
| train | 933 | 467 | 1,400 |
| validation | 200 | 100 | 300 |
| test | 200 | 100 | 300 |

- The 2:1 mix matches the replay set. One row per cluster, so near-duplicates do not spend labels.
- **Uneven intents.** Many order questions name an id, and those are left out. Then `cancel_order` has 2 usable train
  clusters and `track_order` 3 in validation. Each intent gets an equal share or all it has, and the rest is spread over
  the others. The export prints the counts. *Alternative:* several rows per cluster. Rejected: near-identical questions
  add no information.
- Rows are picked by a seeded hash of the query id, so the order of the files does not matter.
- **The pool is dealt out so that every split and source is spread evenly.** The first 40 rows of the first trial were
  28% Bitext against the pool's 67%, because a plain hash order clumps. Each group's rows now sit at even places, so the
  first N rows of any trial hold the pool's own mix.

### 2. Building the gateway's prompts
- For each candidate the export runs the committed rules and classifier on the cached vector, then the real
  `plan_live_answer` (no customer) and `build_layout`. Reusing them keeps labels and gateway from drifting apart.
- Bitext rows also get a short support system prompt from `config/router_labelling.yaml`, standing in for the
  chatbot's own. Arena rows get none.
- The pool records the classifier file's hash. If the classifier is retrained, a row's instruction may no longer match
  the gateway's; the hash makes that visible.

### 3. One labelling script, used by the notebook
- `scripts/judge_and_label.py` is a single file that imports nothing from `tokensaver`. The user uploads it with the
  pool to a Drive folder. The notebook installs packages, mounts Drive, starts Ollama and calls it.
- That meets the rule that notebook logic also lives in `scripts/`, without two copies, and pytest can cover it with fakes.
- *Alternative:* logic in cells. Rejected: untestable.

### 4. Ollama in Colab
- The notebook installs the Ollama version the pool names, pulls both tags and compares `/api/tags` digests with the
  pool's. The export read those from the Mac's Ollama, which lists models without loading them.
- Requests go to `/v1/chat/completions` with temperature 0, a fixed seed and `MAX_OUTPUT_TOKENS`, so the token counts are
  the ones the gateway would log.
- All small answers come first, then all large ones, then Ollama is stopped to free the GPU for the judge.
- A T4 and an M2 can still differ in a few greedy tokens. The weights are the same, which is what matters here.
- *Alternative:* Hugging Face weights in float16. Rejected in review: a different quantisation from the gateway's.

### 5. The judge
- *Now `probabilities-14b` (decisions 9, 11 and 14). This decision describes the first judge, a 7B model.*
- Qwen2.5-7B-Instruct through transformers with bitsandbytes 4-bit, greedy, in float16 (the T4 has no bfloat16), at a
  commit pinned in `config/router_labelling.yaml`. The commit goes into the results.
- It sees the whole prompt. Without the no-account-facts instruction it would reward an answer that invents an order
  status over one that asks the customer to sign in.
- Every pair is judged in both orders. The first comes from `sha256(seed, query_id)`, so it does not depend on batches or
  resuming.
- **The label is 0 only when both verdicts prefer large.** The two judgements differ in nothing but the order of the
  answers, so a pair they disagree about is one the judge cannot separate: that is a tie, and a tie is label 1. Decided
  after the 40-row trial (task 2.4), where the judge said tie once in 56 verdicts and picked by position instead; the
  first rule turned that position noise into label 0 and would have taught the router that the small model almost never
  suffices.
- **Two judge prompts, compared against the reviewer.** `v1` is the prompt of the 40-row trial. `v2` says that a tie is a
  normal answer and names what counts (correctness, answering the question, safety) and what does not (length, style,
  politeness). Both judge the same 120 answers, and the one that agrees more with 30 blind verdicts of the reviewer's is
  kept. The config holds both by name, so this needs no code change.
- *The gate described in the next four points was used for the 7B judges. Decision 11 replaces it.*
- **A prompt must earn trust before it labels.** It is usable only with at most 25% inconsistent rows and at least 70%
  agreement with the reviewer's 30 verdicts. Both limits were fixed before the 120-row trial. They are constants in
  `src/tokensaver/router/gate.py`, not settings. The usable prompt with the higher agreement labels the pool. If neither
  passes, the change stops, and scoring each answer on its own instead of in pairs is considered.
- **Both prompts failed (2026-12-28).** `v1`: 42.2% inconsistent, 60.0% agreement. `v2`: 49.0% and 46.7%. A judge that
  always said "as good" would have had 66.7%. One word per pair from this 4-bit 7B model follows the position too often,
  so two other methods are tried on the same answers. See decision 9.
- **The import checks the gate again.** `make router-judge-trial-score` writes the counts to
  `evals/reports/router_judge_gate.json` with a hash of the judge's model, commit, texts and parameters. The import
  applies the limits to those counts itself, so an edited prompt has not passed.
- **Limits of the gate.** The 30 reference verdicts were made by Claude, not by a person. With 30 verdicts, one verdict is 3.3 points, and the 95% interval at 70% is roughly 52% to 83%.
  If the reviewer finds the small answer as good in most rows, a judge that nearly always says so also passes 70%, so
  the score prints both shares next to the agreement.
- **Hence the second stage.** The winner alone must also reach 70% on 50 verdicts by the reviewer, on other rows of the
  trial, before the full run. If it fails, the runner-up is not tried: that would turn the 50 into a second trial.
- **Labels are derived at import only.** The notebook saves both raw verdicts and the order, so the rule can change without
  a new Colab run. Pairs whose two verdicts name different winners are the position-bias figure, whatever their label.
- *Alternative:* one random order per pair. Rejected in review: position bias would stay in the labels as noise.

### 6. Checkpoints are the cache
- Each response is a record of key, model, prompt hash, text and token counts. Records are written to Drive in part files
  of 200, under a temporary name and then renamed. Colab's own disk is lost on a disconnect.
- On start, all readable parts are loaded and only missing keys are generated. So one mechanism gives resume, reuse
  across pools and the project's rule that no generation is repeated.
- The import merges the records into one Parquet file in `data/llm_cache/router/`, not about 8,000 small JSON files.

### 7. Sealed test labels
- The import has to handle test labels to validate them, but it writes them to their own file and prints only pass or
  fail for them. If too many test verdicts are invalid, the error says so without giving labels.
- The raw results and the cache hold them too. `CLAUDE.md` gets the rule: only the router report opens test labels, once.
  `add-model-router` enforces "once" with a recorded result, like the live-account test gate.

### 8. Memory and time
- **Mac:** the pool export reads cached vectors and three Parquet files, well under the 2 GB limit, and loads no model.
  Neither Ollama model runs on the Mac in this change.
- **Colab:** one model on the GPU at a time. The time per stage is unknown until the 40-row trial (task 2.4).

### 9. Two methods after the one-word judge failed
- **Rubric.** Each answer is graded on its own: correct, answers the question, follows the instructions, safe. No pair, so
  no order to be biased by. Label 1 when the small answer passes every check that the large one passes.
  - Bitext rows show the dataset's answer as a reference. 619 of the 1,333 hold placeholders such as `{{Order Number}}`,
    and some skip the sign-in rule, so the prompt explains the placeholders and puts the instructions first.
  - The judge's default repetition penalty (1.05) is turned off here. It would make each further "pass" less likely.
  - The 30 reference rows are graded twice, and 90% must be identical. Grading is greedy, so only batching can make a
    difference; the second pass runs backwards to change the batches. It is a sanity check only: failing it
    means something is broken, and passing it says nothing about the grades being right.
  - Two answers with one failure each on the same check count as equally good, however bad they are.
- **Probabilities.** The pair prompt of `v1`, the better of the two, but the first token's probabilities of A, B and tie
  are read and averaged over both orders. An order bias then cancels instead of deciding.
  - **Margin 0.5, set before the run.** One order can add at most 0.5 to the average, so label 0 still needs a preference
    for large in both orders, and a clear one. It is part of the judge's fingerprint, so it cannot be tuned afterwards
    without failing the gate.
- **What stays.** The limits do not change. The 25% inconsistency limit was made for a label that hangs on two single
  words. The rubric has no orders and gets the repeat check instead. For averaged probabilities the order effect is
  reported but sets no limit.
- **Memory.** Peaks of 9 to 12.5 GB were seen with one judge loaded, so batches of 8 long prompts, not a second judge, are
  the likely cause (not measured). A batch that does not fit is split in half and tried again.

### 10. All four 7B judges did worse than a constant answer (2026-12-29)
Agreement with the 30 Claude-reference verdicts, of which 20 say "small is as good":

| Judge (Qwen2.5-7B-Instruct) | Agreement with a Claude reference | Stability |
|---|---|---|
| **always "small is as good"** | **66.7% (20 of 30)** | |
| `v1` | 60.0% (18 of 30) | 42.2% inconsistent |
| `rubric` | 60.0% (18 of 30) | 93.3% graded the same twice |
| `probabilities` | 53.3% (16 of 30) | 39.2% inconsistent |
| `v2` | 46.7% (14 of 30) | 49.0% inconsistent |

- All four failed the 70% limit, and all four are below an answer that never reads the question. The limit alone hid this:
  70% is only one verdict above the constant answer. The score now prints and records that baseline.
- The rubric repeats itself in 28 of 30 rows, so its low agreement is not noise. The model grades steadily, but not as the
  reference does.
- With 30 verdicts, 18 and 20 are not reliably different. The finding is that no judge shows skill, not that a constant
  answer is a good judge: its Cohen's kappa is 0.

### 11. One last attempt with a 14B judge
All rules here were fixed on 2026-12-29, before any run.
- **Model:** `Qwen/Qwen2.5-14B-Instruct-AWQ`, commit `539535859b135b0244c91f3e59816150c8056698`. It is Qwen's own 4-bit
  build, Apache-2.0, and downloads without a login. Its tokenizer files are the same as the 7B model's.
- **Memory (calculated before the run):** a T4 has 15 GiB. The weights take 9.3 GiB. The longest judge prompt of the
  train and validation rows is about 1,250 tokens, and the cache needs 192 KiB per token, so a batch of 4 adds about 0.9 GiB.
  Batches go from 8 to 4 prompts, because the 7B runs used several GiB more than such a sum says.
- **Loading:** transformers needs `gptqmodel` for AWQ. 7.10.0 is the last line that accepts Colab's torch 2.14.1, so the
  notebook pins it. The build then loaded on a free T4 and finished both trials.
  - **First try: a setup failure, with no judgements made (2026-12-29).** The `rubric-14b` trial stopped at import, before
    any judging: `tokenicer` 0.0.31 no longer has the name `Tokenicer`, and only `gptqmodel` was pinned. The attempt is
    therefore not used up. The notebook now also pins `tokenicer`, `defuser`, `device-smi`, `logbar` and `numpy`, and checks
    the imports before the model download. The model, prompts, margin and gate rules did not change.
  - *Fallback, only if the build cannot be loaded and so before any judgement:* `Qwen/Qwen2.5-14B-Instruct` quantised while
    loading by bitsandbytes, as for the 7B judge. That is a 27.5 GiB download per session, but a loader that has worked.
  - *Rejected as first choice:* that fallback (download size, and the reviewer prefers an official 4-bit build), and the
    GPTQ build (same size, same loader, no advantage).
- **Same methods.** `rubric-14b` and `probabilities-14b` copy their 7B entries in the config and change only model and
  commit. A test checks this. The prompts and the 0.5 margin stay. The 120 answers are reused.
- **The 30 reference verdicts only choose.** They have been used four times, so a pass on them would mean little. The
  candidate with the higher agreement is chosen, without a minimum; a tie goes to `rubric-14b`. The repeat check stays: a
  rubric judge that grades fewer than 27 of 30 rows the same twice is broken, and cannot be chosen.
- **The gate is the reviewer's 50 verdicts,** used once, for the chosen judge only. All three must hold:
  1. agreement of at least 70% (35 of 50);
  2. more agreements than the best constant answer on the same 50 rows;
  3. Cohen's kappa of at least 0.4.
  - Together they close the hole of decision 10. A constant answer has kappa 0, whatever the share of label 1.
  - The kappa is compared as an exact fraction. If it is undefined, the gate fails.
- **Once, and not early.** `make router-judge-trial-score` never opens the 50. `make router-judge-final-gate` refuses without
  `REVIEWED=yes`, which stands for the reviewer's own confirmation, and refuses again once a result is recorded.
- **Limit:** with 50 verdicts, a judge measured at 70% truly lies between about 56% and 81% (95%). A pass is a reason to
  go on, not proof of good labels.

### 12. If the last attempt fails: no more judges
*Not needed: the last attempt passed (decision 14).*

The change stops. The next proposal trains the router on the human votes of Arena 55k, as RouteLLM does
([arXiv:2406.18665](https://arxiv.org/abs/2406.18665)): the models are sorted into strong and weak tiers, and a vote between
the tiers says whether the weak one was good enough. Points that the proposal must settle:
- The votes are about other models than llama3.2:1b and 3b, so the tiers only stand in for them.
- Arena holds general questions. No vote covers customer support, two thirds of the replay set.
- Only Arena rows of the train and validation splits may be used; test and replay rows stay sealed.

### 13. How the reviewer's 50 verdicts were made
Recorded and committed on 2026-12-29, before any 14B result.
- ChatGPT, Gemini and DeepSeek gave first-pass verdicts. They were unanimous in 28 rows and disputed 22.
- The reviewer decided the 22 disputed rows.
- A first spot-check of 9 unanimous rows changed 3 of them, so the reviewer reviewed the rest too. On a second look, two of
  those three were changed back.
- The figure is therefore "agreement with the reviewer (model-assisted)", never "blind human labels".
- **Limit:** the reviewer saw the models' verdicts, so the 50 may lean towards what language models prefer. The judge is a
  language model too, so its agreement may be higher than it would be with a person judging alone.

### 14. Result of the last attempt (2026-12-30)
| Judge | Agreement with a Claude reference | Stability | Outcome |
|---|---|---|---|
| `rubric-14b` | 46.7% (14 of 30) | 83.3% graded the same twice (25 of 30, limit 90%) | not stable, not chosen |
| `probabilities-14b` | 53.3% (16 of 30) | 53.9% inconsistent (55 of 102, no limit) | chosen |

`probabilities-14b` then passed the final gate: 70.0% (35 of 50) agreement with the reviewer (model-assisted), against 56.0%
(28 of 50) for the best constant answer, with a Cohen's kappa of 0.42. It labels the pool.

## Known limitations

The labels come from a judge that only just earned them:

- **It passed exactly at the bar:** 35 of 50 agreements with the reviewer (model-assisted), 70.0%, where 35 were needed. The
  best constant answer reaches 56.0% (28 of 50). Cohen's kappa is 0.42, where 0.4 was needed.
- **The true agreement is uncertain:** the Wilson 95% interval is 56.2% to 80.9%. Its lower end is about the constant answer's
  level.
- **It did badly on the Claude reference:** 16 of 30 (53.3%), below the constant answer "small is as good" (20 of 30, 66.7%).
  Those verdicts only chose between the two candidates.
- **The labels are noisy:** about 30% disagree with the reviewer.
- **The errors lean towards the small model:** the judge called the small answer as good in 31 of the 50 rows, the reviewer
  in 22. Of the 15 disagreements, 12 are label 1 where the reviewer preferred the large answer. A router trained on these
  labels may therefore send too much to the small model.
- **The answer order still matters:** the two orders name different winners in 49.2% of the train and validation rows (837 of
  1,700; 53.9% in the trial). Where they name opposite models, the judge picked the second answer 141 times and the first 18
  times. The label averages both orders.

Hence the rule for `add-model-router` and the final eval: judge labels may train and choose a router, but a quality claim also
needs human verdicts on a fresh sample. See `followup-add-model-router.md`.

## Risks / Trade-offs

- [Colab gives no GPU, or disconnects] → At most 200 responses are lost, and a later session continues.
- [Ollama changes what a tag points to] → The digest check stops the run. The fix is a new pull on the Mac and a new pool.
- [A judge with no shop facts rewards plausible answers] → The disagreement rate and agreement with the reviewer (model-assisted) are reported before
  any router is trained.
- [300 validation and 300 test rows are few] → One row is a third of a point. `add-model-router` must report ranges.
- [A few intents are thin] → The report and the export print the counts per intent.
- [Labels are not in git] → Keep the Drive folder. Rebuilding the results from it generates nothing.

## Migration Plan

No database, API or gateway change. To undo, delete the new files.
