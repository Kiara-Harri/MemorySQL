# MemorySQL — task runner.
#
# Boring on purpose. `make` is universally understood; every other target
# is a one-liner over `uv` / `docker compose` / `psql`. No magic.

.DEFAULT_GOAL := help
.PHONY: help install test lint typecheck docker-up docker-down migrate migrate-auth clean

help:  ## Show this help.
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2}'

install:  ## Install dev + runtime dependencies via uv.
	uv sync --all-extras --dev

test:  ## Run the test suite.
	uv run pytest

lint:  ## Run ruff lint check.
	uv run ruff check src tests

typecheck:  ## Run mypy on src/memory and src/auth.
	uv run mypy

docker-up:  ## Start Postgres + pgvector via docker compose.
	docker compose up -d

docker-down:  ## Stop Postgres + pgvector.
	docker compose down

migrate:  ## Apply core schema against the running Postgres.
	docker compose exec -T postgres psql -U memorysql -d memorysql < schema/0001_initial.sql

migrate-auth:  ## Apply auth schema (users, sessions) against the running Postgres.
	docker compose exec -T postgres psql -U memorysql -d memorysql < schema/0002_auth.sql

clean:  ## Remove caches and build artefacts.
	rm -rf .pytest_cache .mypy_cache .ruff_cache build dist *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} +
