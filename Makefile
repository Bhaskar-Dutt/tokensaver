.PHONY: up up-obs down run test lint okf-validate eval-fast eval-nightly eval-import final-eval

up:
	docker compose up -d

up-obs:
	docker compose --profile observability up -d

down:
	docker compose --profile observability down

run:
	uv run uvicorn tokensaver.gateway.app:app --reload --port 8000

test:
	uv run pytest -q

lint:
	uv run ruff check . && uv run ruff format --check . && uv run mypy src

okf-validate:
	uv run python tools/okf/skills/okf-generate/scripts/validate.py knowledge --strict

eval-fast:
	uv run python -m tokensaver.evals.run --suite pr

eval-nightly:
	uv run python -m tokensaver.evals.run --suite nightly

eval-import:
	uv run python -m tokensaver.evals.run --import-verdicts evals/reports/verdicts.parquet

final-eval:
	uv run python -m tokensaver.evals.run --suite final --confirm
