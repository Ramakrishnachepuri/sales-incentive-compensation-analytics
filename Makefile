PYTHON ?= python
.DEFAULT_GOAL := help

help: ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

install: ## Install package with dev + dashboard extras
	$(PYTHON) -m pip install -e ".[dev,dashboard]"

data: ## Generate synthetic data, build bronze/silver/gold in DuckDB, run data quality checks
	$(PYTHON) -m salescomp360.cli data

run: ## Calculate payouts, analytics, forecast, what-if, controls and rep statements
	$(PYTHON) -m salescomp360.cli run

demo: ## End-to-end: data, run, then headline metrics + copilot explanation for a sample rep
	$(PYTHON) -m salescomp360.cli demo --rebuild

report: ## Print headline metrics from the last run
	$(PYTHON) -m salescomp360.cli report

serve: ## Run the FastAPI service on :8000
	$(PYTHON) -m uvicorn salescomp360.api:app --host 0.0.0.0 --port 8000

dashboard: ## Run the Streamlit dashboard on :8501
	$(PYTHON) -m streamlit run app/dashboard.py

test: ## Run the test suite
	$(PYTHON) -m pytest

lint: ## Ruff lint + format check
	ruff check . && ruff format --check .

format: ## Auto-format
	ruff check --fix . && ruff format .

docker: ## Build and run API + dashboard with docker compose
	docker compose up --build

clean: ## Remove generated data and artifacts (keeps committed sample artifacts)
	rm -rf data artifacts/statements artifacts/disputes.json

.PHONY: help install data run demo report serve dashboard test lint format docker clean
