"""Starts the real services (mock mode, synthetic KB) on dedicated ports for browser tests."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
PORTS = {"gateway": 18003, "extraction": 18001, "chat": 18002, "ui": 18501}


def _wait(url: str, timeout: float = 40) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"service did not start: {url}")


@pytest.fixture(scope="session")
def services(tmp_path_factory):
    from knowledge.build_index import build

    index = tmp_path_factory.mktemp("e2e_index")
    build(ROOT / "tests/fixtures/kb", index, live=False, force=True)
    var = tmp_path_factory.mktemp("e2e_var")
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("AZURE_", "PRICE_"))},
        "PYTHONPATH": str(ROOT),
        "AI_MODE": "mock",
        "ENABLE_LIVE_AZURE": "false",
        "METRICS_DIR": str(var / "metrics"),
        "USAGE_LEDGER_PATH": str(var / "ledger.json"),
        "KNOWLEDGE_INDEX_DIR": str(index),
        "CHAT_STATE_SECRET": "e2e-secret",
        "GATEWAY_URL": f"http://127.0.0.1:{PORTS['gateway']}",
        "EXTRACTION_URL": f"http://127.0.0.1:{PORTS['extraction']}",
        "CHAT_INTERNAL_URL": f"http://127.0.0.1:{PORTS['chat']}",
        "CHAT_PUBLIC_URL": f"http://localhost:{PORTS['chat']}",
        "CHAT_CORS_ORIGINS": f"http://localhost:{PORTS['ui']},http://127.0.0.1:{PORTS['ui']}",
    }
    py = sys.executable
    cmds = {
        "gateway": [
            py,
            "-m",
            "uvicorn",
            "--factory",
            "services.ai_gateway.app.main:create_app",
            "--port",
            str(PORTS["gateway"]),
        ],
        "chat": [
            py,
            "-m",
            "uvicorn",
            "--factory",
            "services.chat.app.main:create_app",
            "--port",
            str(PORTS["chat"]),
        ],
        "ui": [
            py,
            "-m",
            "streamlit",
            "run",
            "frontend/streamlit_app.py",
            "--server.port",
            str(PORTS["ui"]),
            "--server.headless",
            "true",
            "--browser.gatherUsageStats",
            "false",
        ],
    }
    if (ROOT / "services/extraction/app/main.py").exists():
        cmds["extraction"] = [
            py,
            "-m",
            "uvicorn",
            "--factory",
            "services.extraction.app.main:create_app",
            "--port",
            str(PORTS["extraction"]),
        ]
    procs = {
        n: subprocess.Popen(
            c,
            cwd=ROOT,
            env={**env, "HOME": os.environ.get("HOME", "")},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for n, c in cmds.items()
    }
    try:
        for n in procs:
            _wait(f"http://127.0.0.1:{PORTS[n]}/" + ("" if n == "ui" else "health"))
        yield {"ports": PORTS, "env": env, "procs": procs, "cmds": cmds}
    finally:
        for p in procs.values():
            p.terminate()
        for p in procs.values():
            p.wait(timeout=10)


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()
