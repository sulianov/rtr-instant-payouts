.PHONY: setup test lint demo scenario dashboard deploy

setup:
	uv sync

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

demo:
	@echo "demo: not built yet (thin end-to-end path, Nov 25-27)"

scenario:
	@echo "scenario NAME=$(NAME): not built yet"

dashboard:
	@echo "dashboard: not built yet"

# Deploying publishes to a public URL: only run after explicit OK.
deploy:
	@echo "deploy: not set up yet. Ask before every fly deploy."
