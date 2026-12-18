import httpx
import openai
import pytest

from services.ai_gateway.app.config import GatewaySettings
from services.ai_gateway.app.main import create_app
from services.ai_gateway.app.providers.azure import AzureOpenAIProvider, map_provider_error
from services.ai_gateway.app.providers.base import ChatResult, EmbedResult
from shared.contracts.errors import ErrorCode, ServiceError

CHAT_BODY = {"purpose": "collect_user", "messages": [{"role": "user", "content": "hello"}]}


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")


async def test_health_and_ready_never_call_provider(gateway, capture):
    async with client(gateway) as c:
        assert (await c.get("/health")).json()["status"] == "ok"
        ready = (await c.get("/ready")).json()
    assert ready["mode"] == "mock" and capture.calls == []


async def test_mock_chat_is_labeled(gateway):
    async with client(gateway) as c:
        body = (await c.post("/internal/chat", json=CHAT_BODY)).json()
    assert body["mode"] == "mock" and body["usage"]["cost_status"] == "mock"
    assert body["model_alias"] == "mini" and body["route_reason"] == "collect_user:routine"


async def test_gateway_second_guard_blocks_raw_identifiers(gateway, capture):
    async with client(gateway) as c:
        r = await c.post(
            "/internal/chat",
            json={**CHAT_BODY, "messages": [{"role": "user", "content": "my id is 000000018"}]},
        )
    assert r.status_code == 422 and r.json()["error"]["code"] == "PRIVACY_BLOCKED"
    assert capture.calls == []


async def test_internal_token_enforced(tmp_path):
    s = GatewaySettings(_env_file=None, METRICS_DIR=str(tmp_path), GATEWAY_INTERNAL_TOKEN="t0ken-123")
    async with client(create_app(s)) as c:
        assert (await c.post("/internal/chat", json=CHAT_BODY)).status_code == 401
        ok = await c.post("/internal/chat", json=CHAT_BODY, headers={"X-Internal-Token": "t0ken-123"})
        assert ok.status_code == 200


class FlakyProvider:
    name = "fake"

    def __init__(self, failures):
        self.failures = list(failures)
        self.calls = 0

    async def chat(self, model_alias, request):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return ChatResult(content="ok", input_tokens=10, output_tokens=2)

    async def embed(self, inputs):
        return EmbedResult(vectors=[[0.1] * 4 for _ in inputs], input_tokens=3)

    async def aclose(self):
        pass


def live_settings(tmp_path, **kw):
    base = dict(
        _env_file=None,
        AI_MODE="live",
        ENABLE_LIVE_AZURE=True,
        LIVE_MAX_REQUESTS=10,
        METRICS_DIR=str(tmp_path / "m"),
        USAGE_LEDGER_PATH=str(tmp_path / "l.json"),
        GATEWAY_MAX_RETRIES=2,
    )
    base.update(kw)
    return GatewaySettings(**base)


async def test_live_requires_explicit_enable(tmp_path):
    s = live_settings(tmp_path, ENABLE_LIVE_AZURE=False)
    async with client(create_app(s, provider=FlakyProvider([]))) as c:
        r = await c.post("/internal/chat", json=CHAT_BODY)
    assert r.json()["error"]["code"] == "LIVE_DISABLED"


async def test_transient_errors_retry_with_bound_and_count_against_budget(tmp_path):
    p = FlakyProvider(
        [ServiceError(ErrorCode.RATE_LIMITED, retry_after=0.01), ServiceError(ErrorCode.PROVIDER_UNAVAILABLE)]
    )
    app = create_app(live_settings(tmp_path), provider=p)
    async with client(app) as c:
        body = (await c.post("/internal/chat", json=CHAT_BODY)).json()
    assert p.calls == 3 and [a["status"] for a in body["attempts"]] == ["error", "error", "ok"]
    assert body["usage"]["cost_status"] == "unknown"  # no verified prices configured -> never "0"
    assert app.state.core.ledger.state["live_requests"] == 3


async def test_non_transient_errors_do_not_retry(tmp_path):
    p = FlakyProvider([ServiceError(ErrorCode.PROVIDER_AUTH)])
    async with client(create_app(live_settings(tmp_path), provider=p)) as c:
        r = await c.post("/internal/chat", json=CHAT_BODY)
    assert r.status_code == 502 and r.json()["error"]["code"] == "PROVIDER_AUTH" and p.calls == 1


async def test_budget_exhaustion_stops_calls(tmp_path):
    p = FlakyProvider([])
    async with client(create_app(live_settings(tmp_path, LIVE_MAX_REQUESTS=1), provider=p)) as c:
        assert (await c.post("/internal/chat", json=CHAT_BODY)).status_code == 200
        r = await c.post("/internal/chat", json=CHAT_BODY)
    assert r.json()["error"]["code"] == "BUDGET_EXCEEDED" and p.calls == 1


async def test_cost_estimated_only_with_configured_prices(tmp_path):
    s = live_settings(tmp_path, PRICE_MINI_INPUT_PER_1M=1.0, PRICE_MINI_OUTPUT_PER_1M=2.0)
    async with client(create_app(s, provider=FlakyProvider([]))) as c:
        body = (await c.post("/internal/chat", json=CHAT_BODY)).json()
    assert body["usage"]["cost_status"] == "estimated"
    assert body["usage"]["estimated_cost_usd"] == pytest.approx(10 / 1e6 * 1.0 + 2 / 1e6 * 2.0)


def _req():
    import httpx2

    return httpx2.Request("POST", "https://x")


def _resp(status, headers=None):
    import httpx2

    return httpx2.Response(status, headers=headers or {}, request=_req())


@pytest.mark.parametrize(
    "exc,code",
    [
        (
            openai.RateLimitError("r", response=_resp(429, {"retry-after": "3"}), body=None),
            ErrorCode.RATE_LIMITED,
        ),
        (openai.AuthenticationError("a", response=_resp(401), body=None), ErrorCode.PROVIDER_AUTH),
        (openai.NotFoundError("n", response=_resp(404), body=None), ErrorCode.PROVIDER_NOT_FOUND),
        (openai.InternalServerError("s", response=_resp(500), body=None), ErrorCode.PROVIDER_UNAVAILABLE),
        (openai.APITimeoutError(request=_req()), ErrorCode.TIMEOUT),
    ],
)
def test_provider_error_mapping_hides_provider_text(exc, code):
    err = map_provider_error(exc)
    assert err.code is code and "r" != err.detail
    if code is ErrorCode.RATE_LIMITED:
        assert err.retry_after == 3.0


async def test_azure_adapter_builds_native_payload_and_parses_tool_calls(tmp_path):
    """Uses the real openai SDK against a local mock HTTP transport (no network, no cost)."""
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["body"] = request.read().decode()
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "update_user_profile",
                                        "arguments": '{"fields": {}}',
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
            },
        )

    s = GatewaySettings(
        _env_file=None,
        AI_MODE="live",
        AZURE_OPENAI_ENDPOINT="https://unit.openai.azure.com",
        AZURE_OPENAI_API_KEY="k",
        AZURE_OPENAI_API_VERSION="2024-10-21",
        AZURE_OPENAI_CHAT_MINI_DEPLOYMENT="mini-dep",
        AZURE_OPENAI_CHAT_FULL_DEPLOYMENT="full-dep",
    )
    prov = AzureOpenAIProvider(s)
    import httpx2  # the SDK's own HTTP stack

    def handler2(request):
        r = handler(request)
        return httpx2.Response(r.status_code, json=r.json())

    prov.client = openai.AsyncAzureOpenAI(
        azure_endpoint=s.endpoint,
        api_key="k",
        api_version=s.api_version,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler2)),
    )
    from services.chat.app.tools import COLLECT_TOOLS
    from shared.contracts.gateway import GatewayChatRequest

    req = GatewayChatRequest(
        purpose="collect_user",
        messages=[{"role": "user", "content": "hi"}],
        tools=COLLECT_TOOLS,
        tool_choice="auto",
    )
    res = await prov.chat("mini", req)
    assert "/openai/deployments/mini-dep/chat/completions" in seen["url"]
    assert '"tools"' in seen["body"] and '"parallel_tool_calls":false' in seen["body"].replace(" ", "")
    assert res.tool_calls[0].name == "update_user_profile" and res.input_tokens == 12
