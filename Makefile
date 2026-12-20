PY ?= .venv/bin/python
export PYTHONPATH := $(CURDIR)

.PHONY: install lint test check index index-live verify-index run run-mock e2e evals preflight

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

index-live:         ## rebuild the live ADA-002 index (22 billed embedding calls; needs a running live Gateway)
	$(PY) -m knowledge.build_index --live --confirm-live --out knowledge/index_live --force

run:                ## run all services locally in the mode set in .env (live by default)
	./scripts/run_local.sh

run-mock:           ## run all services offline: mock OCR/LLM/embeddings, no credentials, no cost
	AI_MODE=mock ENABLE_LIVE_AZURE=false KNOWLEDGE_INDEX_DIR= ./scripts/run_local.sh

e2e:                ## browser end-to-end tests (starts services itself)
	$(PY) -m pytest -q -m e2e tests/e2e

evals:              ## offline evaluation harness (mock) -> evals/reports/
	$(PY) -m evals.runners.run_all

preflight:          ## config-only Azure preflight (no network calls)
	$(PY) -m scripts.azure_preflight
