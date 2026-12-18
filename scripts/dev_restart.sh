#!/usr/bin/env bash
# Developer helper: (re)start local services in the background, logs in var/logs/.
cd "$(dirname "$0")/.." && export PYTHONPATH="$PWD" && mkdir -p var/logs
pkill -f "uvicorn --factory services\." 2>/dev/null; pkill -f "streamlit run frontend/streamlit_app.py" 2>/dev/null; sleep 1
PY="${PYTHON:-.venv/bin/python}"
nohup "$PY" -m uvicorn --factory services.ai_gateway.app.main:create_app --host 127.0.0.1 --port 8003 > var/logs/gateway.log 2>&1 &
nohup "$PY" -m uvicorn --factory services.extraction.app.main:create_app --host 127.0.0.1 --port 8001 > var/logs/extraction.log 2>&1 &
nohup "$PY" -m uvicorn --factory services.chat.app.main:create_app --host 127.0.0.1 --port 8002 > var/logs/chat.log 2>&1 &
nohup "$PY" -m streamlit run frontend/streamlit_app.py --server.port 8501 --server.address 127.0.0.1 \
  --browser.gatherUsageStats false --server.headless true > var/logs/ui.log 2>&1 &
for i in $(seq 1 30); do curl -sf localhost:8002/health >/dev/null && curl -sf localhost:8501 >/dev/null && break; sleep 0.5; done
echo "started"
