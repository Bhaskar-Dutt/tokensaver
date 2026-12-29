.PHONY: up up-obs down run db-migrate test test-ollama lint okf-validate data-bitext data data-live-vocabulary data-live-synthetic train-live-data eval-live-data bench-prompt-cache router-pool router-judge-trial-export router-human-sheet router-judge-trial-score router-judge-final-gate router-import router-label-report eval-fast eval-live-account-test eval-nightly eval-import final-eval

up:
	docker compose up -d

up-obs:
	docker compose --profile observability up -d

down:
	docker compose --profile observability down

run:
	HF_HUB_OFFLINE=1 uv run uvicorn --factory tokensaver.gateway.app:create_app --reload --port 8000 --log-config config/logging.yaml

db-migrate:
	uv run alembic upgrade head

test:
	uv run pytest -q

test-ollama:
	uv run pytest -q -m ollama

lint:
	uv run ruff check . && uv run ruff format --check . && uv run mypy src tests scripts

bench-prompt-cache:
	uv run python scripts/bench_prompt_cache.py

okf-validate:
	uv run python .claude/skills/okf-generate/scripts/validate.py knowledge --strict

data-bitext:
	uv run python scripts/download_bitext.py

# The whole data pipeline (add-datasets-and-splits): pinned downloads, then prepare, embed and split, each in
# its own process under a 2 GiB peak-memory limit. An existing data/splits/manifest.parquet decides the splits.
SEED ?= 42
data: data-bitext
	uv run python scripts/download_datasets.py arena
	uv run python scripts/download_datasets.py qqp
	uv run python scripts/prepare_datasets.py --seed $(SEED) prepare
	uv run python scripts/prepare_datasets.py --seed $(SEED) embed
	uv run python scripts/prepare_datasets.py --seed $(SEED) split

# The live-data classifier (add-live-data-bypass): build the English vocabulary of the non-English rule, generate the
# synthetic queries (needs Ollama), train on the committed splits, then evaluate.
data-live-vocabulary:
	uv run python scripts/build_english_vocabulary.py

data-live-synthetic:
	uv run python scripts/generate_live_data_synthetic.py

train-live-data:
	uv run python scripts/train_live_data.py

eval-live-data:
	uv run python scripts/eval_live_data.py

# Labels for the model router (add-router-labels): export the query pool (needs Ollama running, loads no model), label it
# in Colab with notebooks/judge_and_label.ipynb, then import and report.
router-pool:
	uv run python scripts/export_router_pool.py

router-judge-trial-export:
	uv run python scripts/compare_judge_prompts.py export

router-human-sheet:
	uv run python scripts/compare_judge_prompts.py human-sheet

router-judge-trial-score:
	uv run python scripts/compare_judge_prompts.py score

# Once, for the chosen judge only, and only after the reviewer has confirmed the 50 verdicts: REVIEWED=yes.
router-judge-final-gate:
	uv run python scripts/compare_judge_prompts.py final $(if $(filter yes,$(REVIEWED)),--reviewed)

router-import:
	uv run python scripts/import_labels.py

router-label-report:
	uv run python scripts/report_router_labels.py

eval-fast:
	uv run python -m tokensaver.evals.run --suite pr

# Read-once live-account test gate (needs Ollama). Refuses if evals/reports/live_account_test_result.json exists.
eval-live-account-test:
	uv run python scripts/eval_live_account_test.py

eval-nightly:
	uv run python -m tokensaver.evals.run --suite nightly

eval-import:
	uv run python -m tokensaver.evals.run --import-verdicts evals/reports/verdicts.parquet

final-eval:
	uv run python -m tokensaver.evals.run --suite final --confirm
