.PHONY: setup test soak lint demo scenario dashboard deploy

setup:
	uv sync

test:
	uv run pytest -q

# The headline: 10,000 random runs of the invariant test. Takes minutes.
soak:
	HYPOTHESIS_PROFILE=soak uv run pytest -q tests/test_invariants.py --hypothesis-show-statistics

lint:
	uv run ruff check .
	uv run ruff format --check .

demo:
	uv run python -m app.demo

scenario:
	@test -n "$(NAME)" || (echo "usage: make scenario NAME=<name>, e.g. NAME=lost-answers"; exit 1)
	uv run python -m app.demo $(NAME)

dashboard:
	uv run uvicorn --factory app.server:build_app --port 8000

# Deploying publishes to a public URL: only run after explicit OK.
# One machine: the rate limit and the one-run-at-a-time lock live in memory.
deploy:
	fly deploy --ha=false
