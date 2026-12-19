"""Stateless Chat microservice (Part 2). Browser-owned state in, updated state out. No server-side memory."""

from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from services.chat.app.config import ChatSettings, get_settings
from services.chat.app.orchestrator import COLLECT_PROMPT_VERSION, QA_PROMPT_VERSION, ChatOrchestrator
from services.chat.app.rag import load_index
from shared.contracts.chat import ChatRequest, ChatResponse
from shared.contracts.errors import ErrorCode, ServiceError
from shared.gateway_client import GatewayClient
from shared.observability.logging import configure_logging, log_event
from shared.observability.metrics import MetricsStore
from shared.service import install_common

logger = logging.getLogger("chat")


def create_app(settings: ChatSettings | None = None, gateway: GatewayClient | None = None) -> FastAPI:
    s = settings or get_settings()
    configure_logging("chat", s.log_level)
    metrics = MetricsStore("chat", s.metrics_dir)
    secret = s.state_secret.get_secret_value().encode()
    if not secret:
        secret = secrets.token_bytes(32)
        log_event(
            logger,
            "state_secret_ephemeral",
            logging.WARNING,
            reason="CHAT_STATE_SECRET unset: confirmations will not survive restarts/replicas",
        )
    gw = gateway or GatewayClient(s.gateway_url, token=s.gateway_token.get_secret_value())
    index = load_index(Path(s.index_dir))
    orch = ChatOrchestrator(s, gw, index, metrics, secret)
    sem = asyncio.Semaphore(s.max_concurrent_turns)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if index is not None:  # config-only check; the Gateway may not be up yet (then /ready reports later)
            gw_mode = await orch.fetch_gateway_mode()
            if gw_mode is not None and gw_mode != index.mode:
                log_event(
                    logger,
                    "index_mode_mismatch",
                    logging.WARNING,
                    mode=gw_mode,
                    reason="KNOWLEDGE_INDEX_DIR points to an index built for the other AI mode",
                )
        yield
        await gw.aclose()

    app = FastAPI(title="Chat Service", version="1.0.0", lifespan=lifespan)
    app.state.orchestrator = orch
    install_common(app, metrics=metrics, max_body_bytes=s.max_body_bytes, mode_fn=lambda: orch.mode)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.origins(),
        allow_methods=["POST", "GET", "OPTIONS"],
        allow_headers=["Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
        allow_credentials=False,
    )

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "chat"}

    @app.get("/ready")
    async def ready():
        gw_mode = await orch.fetch_gateway_mode()  # config-only Gateway endpoint, never billed
        matches = None if (index is None or gw_mode is None) else gw_mode == index.mode
        return {
            "status": "ready" if index is not None and matches is not False else "degraded",
            "gateway_mode": gw_mode,
            "index_matches_gateway": matches,
            "index": None
            if index is None
            else {
                "records": len(index.records),
                "embedding_mode": index.mode,
                "fingerprint": index.manifest.get("fingerprint"),
            },
            "prompts": [COLLECT_PROMPT_VERSION, QA_PROMPT_VERSION],
            "state_secret_configured": bool(s.state_secret.get_secret_value()),
        }

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest) -> ChatResponse:
        try:
            async with asyncio.timeout(120):
                async with sem:
                    return await orch.handle(req)
        except TimeoutError:
            raise ServiceError(ErrorCode.TIMEOUT, "turn deadline") from None

    @app.get("/v1/metrics/summary")
    async def metrics_summary():
        return {"service": "chat", "summary": metrics.summary()}

    return app
