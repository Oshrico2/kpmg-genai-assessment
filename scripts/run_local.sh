#!/usr/bin/env bash
# Start all services locally without Docker (mock mode by default). Ctrl+C stops everything.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD"
PY="${PYTHON:-.venv/bin/python}"
[ -f knowledge/index/manifest.json ] || "$PY" -m knowledge.build_index
pids=()
"$PY" -m uvicorn --factory services.ai_gateway.app.main:create_app --host 127.0.0.1 --port 8003 & pids+=($!)
"$PY" -m uvicorn --factory services.extraction.app.main:create_app --host 127.0.0.1 --port 8001 & pids+=($!)
"$PY" -m uvicorn --factory services.chat.app.main:create_app --host 127.0.0.1 --port 8002 & pids+=($!)
"$PY" -m streamlit run frontend/streamlit_app.py --server.port 8501 --server.address 127.0.0.1 \
  --browser.gatherUsageStats false --server.headless true & pids+=($!)
trap 'kill "${pids[@]}" 2>/dev/null' INT TERM EXIT
echo "UI: http://localhost:8501"
wait
