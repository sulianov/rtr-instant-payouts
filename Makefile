.PHONY: setup test lint demo scenario dashboard deploy

setup:
	uv sync

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

demo:
	uv run python -m app.demo

scenario:
	@echo "scenario NAME=$(NAME): not built yet"

dashboard:
	uv run uvicorn --factory app.server:build_app --port 8000

# Deploying publishes to a public URL: only run after explicit OK.
deploy:
	@echo "deploy: not set up yet. Ask before every fly deploy."
