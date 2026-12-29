# Proposal: add-router-labels

## Why

The model router needs to know which questions the small model answers as well as the large one. Nobody has those
labels yet. This change produces them, for free, and checks them. `add-model-router` then trains on them.

## What Changes

- **Pool (Mac).** `scripts/export_router_pool.py` writes 2,000 queries to Parquet: 1,400 train, 300 validation and 300
  test, each drawn from its own split in the manifest and never from the replay set. Two thirds are Bitext, one third
  Arena.
- **The prompts the gateway would send.** `add-model-router` will route every request that carries no account records,
  so the pool covers live-classified questions too. Those get the gateway's "no account facts" instruction, as they
  would without a signed-in customer. Questions that name an id are left out: the gateway answers them itself.
- **Answers (Colab).** `notebooks/judge_and_label.ipynb` runs Ollama on the free T4 and answers with the same
  `llama3.2:1b` and `llama3.2:3b` tags as the gateway. It stops if their digests differ from the Mac's.
- **Judging (Colab).** An open instruct model of at most 14B (Qwen2.5 in 4-bit, the only Hugging Face weights) compares the two
  answers blind, twice, with the order swapped. Both raw verdicts are saved. The config holds every judge prompt by
  name, so two prompts can be compared on the same answers.
- **Checkpoints and cache.** Every response is saved to Google Drive in batches of 200, keyed by a hash of model,
  prompt and parameters. A new run repeats nothing already saved. The import copies them all to `data/llm_cache/`.
- **Import (Mac).** `scripts/import_labels.py` validates the results, derives the labels and stores them in `data/processed/`, with
  the Ollama digests.
- **Two judging methods**, after the one-word pair judge failed the trust gate with both prompts. *Rubric:* each answer
  is graded alone on four checks, and label 1 means the small answer passes every check that the large one passes.
  *Probabilities:* the judge's probabilities of A, B and tie are averaged over both orders, and label 0 needs a
  preference for large above a margin fixed before the run. Labels are derived at import only.
- **Trust gate.** All four 7B judges failed on the 120-row trial, and all did worse than a constant answer. One last
  attempt repeats the two newer methods with a 14B judge. The 30 reference verdicts made by Claude only choose between the
  two. The chosen one must then agree with at least 70% of 50 model-assisted verdicts by the reviewer, beat the best constant answer on
  them, and reach a Cohen's kappa of 0.4. This is computed once. If it fails, the change stops and training on Arena 55k's
  human votes is proposed instead. The import refuses labels from any other judge.
- **Sealed test labels.** They go to a file of their own, and nothing in this change prints or summarises them. The
  router report in `add-model-router` reads them once.
- **Label report.** `evals/reports/router_labels.md`: label shares, pass rates per check or the effect of the
  answer order, and the judge's agreement with the reviewer (model-assisted) on 50 rows. Train and validation rows only.

## Capabilities

### New Capabilities
- `router-labelling`: the query pool, the blind judged labels, their checkpoints and cache, their validation on import,
  the sealed test labels and the label report.

### Modified Capabilities

None. The gateway does not change.

## Impact

- **Depends on** (all archived): `add-datasets-and-splits` (splits, manifest, cached embeddings), `add-live-data-bypass`
  (the live decision), `add-live-account-context` (the no-account-facts instruction and the sign-in rule).
- **Used by:** `add-model-router`, proposed after this change is archived. The decisions already made for it are in
  `followup-add-model-router.md`, next to this file.
- **New code:** `src/tokensaver/router/pool.py` and `labels.py`, `scripts/export_router_pool.py`,
  `scripts/judge_and_label.py`, `scripts/import_labels.py`, `scripts/report_router_labels.py`,
  `notebooks/judge_and_label.ipynb`.
- **New files, committed:** `config/router_labelling.yaml`, `evals/datasets/router_human_labels.csv` (the reviewer's
  model-assisted verdicts), `evals/reports/router_labels.md`.
- **New files, not committed** (git ignores these folders): `data/processed/router_pool.parquet`,
  `router_labels.parquet` and `router_labels_test.parquet`.
- **New folders:** `data/raw/router/` (results from Colab) and `data/llm_cache/router/`.
- **Env vars:** none new. `SMALL_MODEL` is read for the first time. `JUDGE_MODEL`, never used, is removed: a judge is a
  model with a pinned commit, and both are in `config/router_labelling.yaml`.
- **Dependencies:** none on the Mac. Colab installs Ollama, `bitsandbytes` and `gptqmodel` for the session.
- **Make targets:** `router-pool`, `router-judge-trial-export`, `router-human-sheet`, `router-judge-trial-score`,
  `router-judge-final-gate`,
  `router-import`, `router-label-report`.
- **Project rule changed:** `CLAUDE.md` and `openspec/config.yaml` say only `make final-eval` reads test splits. This
  adds a second, narrow exception: this change may export and label 300 `queries_test` rows, but evaluates nothing on
  them. Only the router report of `add-model-router` reads their labels, once. The replay set stays untouched.
- **Human steps:** run the notebook, and judge 50 answer pairs.
- **Cost:** none. Free Colab and local tools only.

## Out of scope

- Training, choosing or evaluating a router, the gateway wiring and the savings-report fix (`add-model-router`).
- Labels for requests that carry account records: those stay on the large model.
- Conversations with more than one user message, and answers grounded in the OKF bundle (`add-grounded-answers` changes
  the prompts and must relabel).
