"""AI Gateway: the sole Azure OpenAI caller. Internal network only (never published to the browser)."""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header

from services.ai_gateway.app.config import GatewaySettings, get_settings
from services.ai_gateway.app.core import GatewayCore
from services.ai_gateway.app.providers.mock import MockProvider
from shared.contracts.errors import ErrorCode, ServiceError
from shared.contracts.gateway import (
    EmbeddingRequest,
    EmbeddingResponse,
    GatewayChatRequest,
    GatewayChatResponse,
)
from shared.observability.logging import configure_logging
from shared.observability.metrics import MetricsStore
from shared.service import install_common


def build_provider(s: GatewaySettings, tap=None):
    if s.live:
        missing = [
            n
            for n, v in [
                ("AZURE_OPENAI_ENDPOINT", s.endpoint),
                ("AZURE_OPENAI_API_VERSION", s.api_version),
                ("AZURE_OPENAI_CHAT_MINI_DEPLOYMENT", s.mini_deployment),
                ("AZURE_OPENAI_CHAT_FULL_DEPLOYMENT", s.full_deployment),
            ]
            if not v
        ]
        if not s.api_key.get_secret_value():
            missing.append("AZURE_OPENAI_API_KEY")
        if missing:
            raise RuntimeError("live mode missing configuration: " + ", ".join(missing))
        from services.ai_gateway.app.providers.azure import AzureOpenAIProvider

        return AzureOpenAIProvider(s, tap=tap)
    return MockProvider(tap=tap)


def create_app(settings: GatewaySettings | None = None, provider=None) -> FastAPI:
    s = settings or get_settings()
    configure_logging("ai_gateway", s.log_level)
    metrics = MetricsStore("ai_gateway", s.metrics_dir)
    core = GatewayCore(s, provider or build_provider(s), metrics)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await core.provider.aclose()

    app = FastAPI(title="AI Gateway", version="1.0.0", lifespan=lifespan)
    app.state.core = core
    install_common(app, metrics=metrics, max_body_bytes=512_000, mode_fn=s.mode)

    async def internal_auth(x_internal_token: str | None = Header(default=None)) -> None:
        expected = s.internal_token.get_secret_value()
        if expected and not hmac.compare_digest(expected, x_internal_token or ""):
            raise ServiceError(ErrorCode.UNAUTHORIZED)

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "ai_gateway"}

    @app.get("/ready")
    async def ready():
        # Configuration-only readiness. Never calls the provider (no billed health checks).
        return {
            "status": "ready",
            "mode": s.mode(),
            "live_enabled": s.enable_live_azure,
            "deployments_configured": {
                "mini": bool(s.mini_deployment),
                "full": bool(s.full_deployment),
                "embeddings": bool(s.embeddings_deployment),
            },
            "live_budget_remaining": core.ledger.remaining() if s.live else None,
        }

    @app.post("/internal/chat", response_model=GatewayChatResponse, dependencies=[Depends(internal_auth)])
    async def chat(req: GatewayChatRequest) -> GatewayChatResponse:
        return await core.chat(req)

    @app.post("/internal/embeddings", response_model=EmbeddingResponse, dependencies=[Depends(internal_auth)])
    async def embeddings(req: EmbeddingRequest) -> EmbeddingResponse:
        return await core.embed(req)

    @app.get("/internal/metrics/summary", dependencies=[Depends(internal_auth)])
    async def metrics_summary():
        return {
            "service": "ai_gateway",
            "mode": s.mode(),
            "summary": metrics.summary(),
            "ledger": core.ledger.state if s.live else None,
        }

    return app
