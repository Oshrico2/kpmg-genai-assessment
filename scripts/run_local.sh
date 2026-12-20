#!/usr/bin/env bash
# Start all services locally without Docker. Ctrl+C stops everything.
#   make run        live Azure mode from .env (the default in .env.example)
#   make run-mock   offline mock mode: no keys, no network, no cost
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD"
PY="${PYTHON:-.venv/bin/python}"

if [ ! -x "$PY" ]; then
  echo "Python environment not found. Run:  make install" >&2
  exit 1
fi
if [ ! -f .env ] && [ -z "${AI_MODE:-}" ]; then
  echo "No .env file. Either:" >&2
  echo "  cp .env.example .env    and fill in the four REQUIRED Azure values, then  make run" >&2
  echo "  make run-mock           to try the app offline without any credentials" >&2
  exit 1
fi

# Effective mode exactly as the services resolve it (environment overrides .env)
MODE="$("$PY" -c 'from services.ai_gateway.app.config import GatewaySettings as S; print(S().mode())')"
if [ "$MODE" = "live" ]; then
  # config-only check (no network, redacted output): stops with a readable message if a value is missing
  "$PY" -m scripts.azure_preflight || {
    echo "Live mode is not configured yet: fill the REQUIRED values in .env (or use: make run-mock)." >&2
    exit 1
  }
  "$PY" -m knowledge.verify_index || {
    echo "The live knowledge index is missing or stale. Rebuild it with: make index-live" >&2
    exit 1
  }
else
  [ -f knowledge/index/manifest.json ] || "$PY" -m knowledge.build_index
fi

# Default ports 8001 (extraction), 8002 (chat), 8003 (gateway), 8501 (UI). If they are busy, shift all of them:
#   PORT_OFFSET=100 make run   ->  8101, 8102, 8103, 8601
OFF="${PORT_OFFSET:-0}"
EX_PORT=$((8001 + OFF)); CH_PORT=$((8002 + OFF)); GW_PORT=$((8003 + OFF)); UI_PORT=$((8501 + OFF))
if [ "$OFF" != "0" ]; then
  export GATEWAY_URL="http://127.0.0.1:$GW_PORT" EXTRACTION_URL="http://127.0.0.1:$EX_PORT"
  export CHAT_INTERNAL_URL="http://127.0.0.1:$CH_PORT" CHAT_PUBLIC_URL="http://localhost:$CH_PORT"
  export CHAT_CORS_ORIGINS="http://localhost:$UI_PORT,http://127.0.0.1:$UI_PORT"
fi

pids=()
"$PY" -m uvicorn --factory services.ai_gateway.app.main:create_app --host 127.0.0.1 --port "$GW_PORT" & pids+=($!)
"$PY" -m uvicorn --factory services.extraction.app.main:create_app --host 127.0.0.1 --port "$EX_PORT" & pids+=($!)
"$PY" -m uvicorn --factory services.chat.app.main:create_app --host 127.0.0.1 --port "$CH_PORT" & pids+=($!)
"$PY" -m streamlit run frontend/streamlit_app.py --server.port "$UI_PORT" --server.address 127.0.0.1 \
  --browser.gatherUsageStats false --server.headless true & pids+=($!)
trap 'kill "${pids[@]}" 2>/dev/null' INT TERM EXIT
echo "Mode: $MODE   UI: http://localhost:$UI_PORT"
wait
