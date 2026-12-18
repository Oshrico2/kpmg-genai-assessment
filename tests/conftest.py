from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from knowledge.build_index import build
from services.ai_gateway.app.config import GatewaySettings
from services.ai_gateway.app.main import create_app as gateway_app
from services.ai_gateway.app.providers.mock import MockProvider
from services.chat.app.config import ChatSettings
from services.chat.app.main import create_app as chat_app
from shared.gateway_client import GatewayClient

ROOT = Path(__file__).resolve().parent.parent
KB_FIXTURE = ROOT / "tests" / "fixtures" / "kb"
REAL_KB = ROOT / "phase2_data"
REAL_FORMS = ROOT / "phase1_data"


@pytest.fixture(scope="session")
def synthetic_index(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("kb_index")
    build(KB_FIXTURE, out, live=False, force=True)
    return out


class Capture:
    """Records the exact provider payload right before the (mock) SDK call."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, op: str, kwargs: dict) -> None:
        self.calls.append((op, json.loads(json.dumps(kwargs, ensure_ascii=False, default=str))))

    def blob(self) -> str:
        return json.dumps(self.calls, ensure_ascii=False).lower()


@pytest.fixture
def capture() -> Capture:
    return Capture()


@pytest.fixture
def gw_settings(tmp_path) -> GatewaySettings:
    return GatewaySettings(
        _env_file=None, METRICS_DIR=str(tmp_path / "m"), USAGE_LEDGER_PATH=str(tmp_path / "ledger.json")
    )


@pytest.fixture
def gateway(gw_settings, capture):
    return gateway_app(gw_settings, provider=MockProvider(tap=capture))


@pytest.fixture
def gateway_client(gateway):
    return GatewayClient("http://gateway", transport=httpx.ASGITransport(app=gateway))


@pytest.fixture
def chat_settings(tmp_path, synthetic_index) -> ChatSettings:
    return ChatSettings(
        _env_file=None,
        METRICS_DIR=str(tmp_path / "m"),
        KNOWLEDGE_INDEX_DIR=str(synthetic_index),
        CHAT_STATE_SECRET="test-secret",
    )


@pytest.fixture
async def chat(chat_settings, gateway_client):
    app = chat_app(chat_settings, gateway=gateway_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://chat") as client:
        yield client


async def turn(client, state, message=None, *, locale="en", event="message", review_revision=None):
    body = {"state": state or {}, "locale": locale, "event": event}
    if message is not None:
        body["message"] = message
    if review_revision is not None:
        body["reviewRevision"] = review_revision
    r = await client.post("/v1/chat", json=body)
    return r.status_code, r.json()
