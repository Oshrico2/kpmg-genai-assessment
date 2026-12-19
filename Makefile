PY ?= .venv/bin/python
export PYTHONPATH := $(CURDIR)

.PHONY: install lint test check index verify-index run e2e evals preflight

install:            ## create venv and install pinned dev dependencies
	python3.12 -m venv .venv && $(PY) -m pip install -r requirements/dev.txt

lint:
	$(PY) -m ruff check . && $(PY) -m ruff format --check .

test:               ## offline unit + integration tests (no credentials, no network)
	$(PY) -m pytest -q

check: lint test

index:              ## build the local KB index with offline mock vectors
	$(PY) -m knowledge.build_index

verify-index:       ## offline check of the index Chat would load (mode vs AI_MODE, stale sources, shapes)
	$(PY) -m knowledge.verify_index

run:                ## run all services locally (mock mode by default)
	./scripts/run_local.sh

e2e:                ## browser end-to-end tests (starts services itself)
	$(PY) -m pytest -q -m e2e tests/e2e

evals:              ## offline evaluation harness (mock) -> evals/reports/
	$(PY) -m evals.runners.run_all

preflight:          ## config-only Azure preflight (no network calls)
	$(PY) -m scripts.azure_preflight
