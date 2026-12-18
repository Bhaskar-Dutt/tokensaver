.PHONY: up up-obs down run db-migrate test test-ollama lint okf-validate data-bitext bench-prompt-cache eval-fast eval-nightly eval-import final-eval

up:
	docker compose up -d

up-obs:
	docker compose --profile observability up -d

down:
	docker compose --profile observability down

run:
	uv run uvicorn --factory tokensaver.gateway.app:create_app --reload --port 8000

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

eval-fast:
	uv run python -m tokensaver.evals.run --suite pr

eval-nightly:
	uv run python -m tokensaver.evals.run --suite nightly

eval-import:
	uv run python -m tokensaver.evals.run --import-verdicts evals/reports/verdicts.parquet

final-eval:
	uv run python -m tokensaver.evals.run --suite final --confirm
