# TokenSaver: LLM cost-optimisation gateway

An OpenAI-compatible proxy between a customer-support chatbot and LLM providers.
Goal: cut projected LLM cost by 50% or more (token counts priced at Claude API list prices) with answer
quality within 5% of a large-model-only baseline, proven on a held-out replay set.
This build is 100% free: local models via Ollama, bulk judging in a free Colab GPU notebook. Features: semantic cache, trained model router, live-data bypass,
context compression, prompt caching, RAG over an OKF knowledge bundle, OKF-based cache invalidation,
guardrails, reliability, evals, observability.

## Workflow: OpenSpec, always
- Every feature is an OpenSpec change: propose -> human review -> apply -> test -> archive.
- Do not write feature code outside an active change in `openspec/changes/`.
- Requirements use SHALL/MUST. Every requirement has GIVEN/WHEN/THEN scenarios.
- Every scenario maps to at least one pytest test or eval. Name tests after the scenario.
- Keep changes small: one change = one or two working sessions.
- tasks.md ends with: tests pass, `make lint` passes, evals for this change pass, docs updated.

## Machine limits: MacBook M2, 8 GB RAM
- Day to day only `make up` (Redis + PostgreSQL). Observability stack only via `make up-obs`.
- Ollama holds one model in memory at a time (OLLAMA_MAX_LOADED_MODELS=1). Code must not assume
  both models are loaded; expect a few seconds of load time when switching between small and large.
- Generation is slow on CPU/GPU-shared memory: cap MAX_OUTPUT_TOKENS (256) and keep replay sets small
  (1,000 queries). Long replays run overnight or in Colab.
- Embeddings: BAAI/bge-small-en-v1.5 via sentence-transformers, batch size 32 or less. Data scripts use
  EMBEDDING_DEVICE ("mps", CPU fallback); the gateway uses GATEWAY_EMBEDDING_DEVICE ("cpu": as fast for one query,
  about 1 GB less memory).
- One shared embedding encoder per gateway process, created once in the app lifespan (`Services.encoder`, from
  `add-live-data-bypass`). The live-data classifier, the semantic cache and RAG reuse it; never load a second copy.
  Warm up through the same path a request takes (worker thread and lock), not with a bare encode.
- No local LLM inference larger than 3B parameters. No local fine-tuning of transformers.
  GPU training goes in a Colab notebook in `notebooks/`; the trained artefact is saved to `models/`
  and the same training logic is kept as a script in `scripts/` for reproducibility.
- Datasets: store as Parquet in `data/processed/`; never load a file over 500 MB fully into memory.

## Stack and code rules
- Python 3.12, uv, FastAPI, async httpx, pydantic-settings for config (read from .env).
- Redis Stack for vectors (HNSW) and cache; PostgreSQL for request and cost logs.
- Type hints everywhere; ruff + mypy clean; pytest for everything.
- Never hard-code secrets or model names; read them from settings.
- Models: SMALL_MODEL=llama3.2:1b and LARGE_MODEL=llama3.2:3b via Ollama (OpenAI-compatible API, `openai` SDK
  with base_url). Judge: an open instruct model up to 14B, Colab only, never on the Mac; its name and
  commit are in `config/router_labelling.yaml`.
- Providers sit behind one `Provider` interface (chat, stream, count tokens). Ollama is the default
  adapter. A paid adapter (Claude) may exist but stays disabled while MAX_SPEND_USD=0.

## Zero-cost rules
- This project spends no money. Any code path that would call a paid API refuses while MAX_SPEND_USD=0.
- Cost is PROJECTED: token counts priced with config/prices.yaml (local model -> the Claude model it stands in for).
  Always label it "projected cost at Claude list prices" in reports, dashboards and the README.
- Cache every LLM response used for datasets/evals in `data/llm_cache/`, keyed by a hash of
  (model, prompt, params), so the same generation is never repeated.
- Bulk labelling and judging happen in `notebooks/` on a free Colab GPU: the repo exports a Parquet of
  inputs, the notebook returns a Parquet of labels/scores, a script imports and validates them.
- Unit tests and CI mock the provider; they never need Ollama or a GPU.

## OKF knowledge bundle (`knowledge/`)
- OKF version 0.3. `index.md` declares okf_version and links every concept.
- Every concept has: type (Policy or Procedure), description, tags, sources, generated (by, at), stale_after.
- NEVER write or edit the `verified` field. Only the human reviewer adds it after reading the concept.
- Links between concepts use normal Markdown links to the file, not wiki links.
- `make okf-validate` must pass. The validator checks structure only, not truth: groundedness evals check truth.
- Stamp `generated` and `stale_after` with `uv run python scripts/okf_stamp.py --model <your own model ID> <file>`
  right after writing a concept. Never write `generated` by hand or guess a model name.
- Keep Bitext placeholders (`{{Order Number}}`) exactly as the answers spell them. State no number, fee, time or
  contact detail that the cited answers lack; `tokensaver.okf.unsupported_facts` and the bundle tests check this.
- State each rule once, in its policy. Procedures hold steps and link to the policy instead of repeating it.
- NEVER run `tokensaver okf verify` or `tokensaver okf unverify`, and never write `knowledge/verified.lock`.
  Only the human reviewer does, in their own terminal.
- Live-data test hard cases, likewise reviewer only, in their own terminal:
  - NEVER run `scripts/eval_live_data.py review`, and never write `evals/datasets/live_data_hard_cases_test.review.json`.
  - NEVER open or edit `evals/datasets/live_data_hard_cases_test.jsonl`; read it only through `make eval-live-data`.
    Change nothing (rules, data, threshold, hard cases) in response to its results.

## RAG rules
- Retrieve only concepts that are verified, not deprecated, and not past stale_after.
  "Usable" means `tokensaver.okf.is_usable(concept, now)`: a current `human:` verification whose locked hash in
  `knowledge/verified.lock` matches the body, status `stable`, and not stale. Drafts are never usable.
- Follow superseded_by to the replacement concept.
- Retrieval = BM25 + dense vectors fused with reciprocal rank fusion, then a cross-encoder reranker
  (default cross-encoder/ms-marco-MiniLM-L-6-v2). Low top rerank score -> "I don't know" with no LLM call.
- Every factual sentence cites a retrieved chunk as [path.md#section]; citations are verified with an NLI
  cross-encoder (cross-encoder/nli-deberta-v3-small). Unsupported sentences are dropped; only fully verified
  answers may be cached.
- Each cached answer stores the concept ids + content hashes it used (for invalidation).

## Tenant budgets
- Budgets are in projected USD per calendar month. Reserve worst-case cost atomically in Redis before a call,
  settle after, release on failure. Policies: `block` (429 budget_exceeded) or `degrade` (small model only).

## Evals and data hygiene
- Splits are grouped by near-duplicate clusters (cosine >= 0.98, chosen from same-intent band samples; see
  `data/README.md`) and stratified by intent. The leakage check uses the same threshold.
- Live-account eval, reviewer only like the live-data hard cases: NEVER delete or edit
  `evals/reports/live_account_test_result.json`, and never read `evals/datasets/live_account_test.jsonl` outside
  `make eval-live-account-test`. Tune instructions and selection on the dev split only, and change nothing in
  response to the test result: a failure is reported to the reviewer, who decides.
- Tune only on validation data. Test splits are read only by `make final-eval`. Two exceptions:
  - the live-data synthetic generation (`make data-live-synthetic`) looks up the cached vectors of `queries_test` and
    `replay_test` to drop near-duplicates of them, and records counts only;
  - `add-router-labels` may export and label 300 `queries_test` queries, but nothing in it evaluates on them. Only the
    router report of `add-model-router` reads the test labels (`data/processed/router_labels_test.parquet`), once.
    Never open, print or summarise them otherwise, nor the test rows of `data/raw/router/` or `data/llm_cache/router/`.
- Router labels, reviewer only: NEVER write a verdict in `evals/datasets/router_human_labels.csv` or
  `evals/datasets/router_judge_trial.csv`. Label 1: the small answer is as good; each judging method's rule is in
  `src/tokensaver/router/judging.py`. Derived at import only. A pair the reviewer has already seen
  with its model names is listed in `shown_pairs` and kept out of both sheets.
- Judge trust gate: all four 7B judges failed. `probabilities-14b` passed the final gate on 2026-12-30, exactly at the bar,
  and is the only judge that may label. Its rules, for the record: one last attempt, the `candidates` in
  `config/router_labelling.yaml`, on the 120 trial answers. The 30 verdicts by Claude ("agreement with a Claude reference")
  only choose between the candidates; a `rubric` judge must repeat >= 90% of its grades to be chosen. The gate is the
  reviewer's 50 verdicts, for the chosen judge only: >= 70% agreement AND more than the best constant answer AND Cohen's
  kappa >= 0.4. If it fails, add no other judge: stop and propose training on Arena 55k's human votes.
  NEVER compute anything on the 50, nor run `make router-judge-final-gate REVIEWED=yes`, before the reviewer says in the
  chat that they have reviewed them; it works once. Call the figure "agreement with the reviewer (model-assisted)", never "blind human labels"
  (design decision 13). NEVER change these limits, the prompts or the margin, or edit
  `evals/reports/router_judge_gate.json` by hand; only the two `make router-judge-*` scoring targets write it.
- The final replay set (`data/processed/replay_test.parquet`) holds out 3,000 queries (2,000 Bitext, 1,000 Arena);
  `make final-eval` replays its 1,000-query `in_final_replay` subset. It is never used by PR or nightly evals.
- `data/splits/manifest.parquet` is the record of the splits. Never delete or regenerate it without the reviewer's
  approval; a fingerprint or rebuild mismatch is an error to report, not to work around.
- Report every headline number as mean and range over 3 runs, with judge-vs-human agreement.

## Decisions
- Datasets: Bitext customer support (`bitext/Bitext-customer-support-llm-chatbot-training-dataset`) is the main
  source, plus `lmarena-ai/arena-human-preference-55k` and GLUE QQP. Bitext answers are also the source material
  for the OKF knowledge bundle.
- Token counting: no gated tokenizer. Before a call, estimate tokens as ceil(characters / 3.5) plus a 20% safety
  margin, and use that estimate only for budget reservations. After the call, settle with the exact counts from
  Ollama's `usage` field. Projected cost always uses the exact counts.
- Live data: any query that needs one specific customer's order, payment, refund, invoice or account state (for
  example tracking or cancelling an order, a refund status, a payment problem). General policy and how-to
  questions are static. The intent labels are in `config/live_data_intents.yaml` (9 live, 18 static); the rules
  (identifier, non-English) run before the classifier (`tokensaver.classifier`). When the decision cannot be made,
  the request is live. A mock account service with seeded fake data (`tokensaver.accounts`) answers live queries.
- Live requests never read or write a response cache: every response cache sits behind `CacheGate`.
  Customer-specific data always goes after the cacheable prefix, just before the last user message.
- Customer identity (`add-live-account-context`): the customer id comes ONLY from the tenant backend's signed
  headers (`X-Customer-Id`, `-Timestamp`, `-Signature`), never from chat text. Account lookups use that id only.
  Whether something is on the account (an unknown or foreign id, an empty section) is decided in code with a fixed
  answer, never by the model. Live answers and fixed answers are never cached. No log line or request-log column
  may hold a customer id, record id, account fact, signing secret or signature: log `customer_hash` instead.
- GitHub: create the remote repo only at `add-load-tests-ci` (`brew install gh`, `gh auth login`, `gh repo create`).

## Commands
make up | make up-obs | make down | make db-migrate | make run | make test | make test-ollama | make lint | make okf-validate
make bench-prompt-cache (needs `make run` and the `bench` tenant's key in TOKENSAVER_API_KEY)
make data-live-vocabulary | make data-live-synthetic (needs Ollama) | make train-live-data | make eval-live-data
make router-pool (needs Ollama running) | Colab: notebooks/judge_and_label.ipynb | make router-import | make router-label-report
make router-judge-trial-export | make router-human-sheet | make router-judge-trial-score (chooses a judge)
make router-judge-final-gate REVIEWED=yes (once, after the reviewer has confirmed the 50 verdicts)
make data-bitext (download the Bitext dataset at its pinned revision into data/raw/bitext/)
make data (pinned downloads of all datasets, then prepare, embed and split; SEED ?= 42; peak memory under 2 GiB per step)
uv run tokensaver okf verify <concept> --by <name> | uv run tokensaver okf unverify <concept> (reviewer only, interactive)
make eval-fast (PR suite) | make eval-nightly + Colab judging + make eval-import | make final-eval (once, at the end)
make eval-live-account-test (the read-once live-account test gate; needs Ollama; refuses once its result exists)
uv run tokensaver tenants create-signing-secret <tenant> | uv run tokensaver tenants rotate-signing-secret <tenant>
