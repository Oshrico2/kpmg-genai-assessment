"""Extraction service (Part 1): upload -> Azure DI layout -> masked LLM mapping -> exact JSON + validation report."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, UploadFile

from services.extraction.app.config import ExtractionSettings, get_settings
from services.extraction.app.extractor import PROMPT_VERSION, Extractor
from services.extraction.app.ocr.text_layer import MockOCR
from services.extraction.app.upload import sniff_and_validate
from shared.contracts.errors import ErrorCode, ServiceError
from shared.contracts.extraction import ExtractResponse
from shared.gateway_client import GatewayClient
from shared.observability.context import current_request_id
from shared.observability.logging import configure_logging, log_event
from shared.observability.metrics import MetricsStore
from shared.service import install_common

logger = logging.getLogger("extraction")


class LiveOCRBudget:
    """Single-instance cap on billed OCR calls (separate from the Gateway's LLM ledger)."""

    def __init__(self, cap: int):
        self.cap, self.used = cap, 0
        self.lock = asyncio.Lock()

    async def reserve(self) -> None:
        async with self.lock:
            if self.used >= self.cap:
                raise ServiceError(ErrorCode.BUDGET_EXCEEDED, "LIVE_MAX_OCR_REQUESTS reached or not set")
            self.used += 1


def build_ocr(s: ExtractionSettings):
    if s.ai_mode == "live":
        if not (s.di_endpoint and s.di_key.get_secret_value()):
            raise RuntimeError("live mode missing AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT / _API_KEY")
        from services.extraction.app.ocr.azure_di import AzureLayoutOCR

        return AzureLayoutOCR(
            s.di_endpoint,
            s.di_key.get_secret_value(),
            s.di_model_id,
            s.di_api_version,
            high_resolution=s.di_high_resolution,
        )
    return MockOCR()


def create_app(
    settings: ExtractionSettings | None = None, gateway: GatewayClient | None = None, ocr=None
) -> FastAPI:
    s = settings or get_settings()
    configure_logging("extraction", s.log_level)
    metrics = MetricsStore("extraction", s.metrics_dir)
    gw = gateway or GatewayClient(s.gateway_url, token=s.gateway_token.get_secret_value())
    ocr_engine = ocr or build_ocr(s)
    extractor = Extractor(gw, metrics)
    sem = asyncio.Semaphore(s.max_concurrent)
    budget = LiveOCRBudget(s.live_max_ocr_requests)
    live = s.ai_mode == "live"

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await gw.aclose()
        await ocr_engine.aclose()

    app = FastAPI(title="Extraction Service", version="1.0.0", lifespan=lifespan)
    install_common(
        app,
        metrics=metrics,
        max_body_bytes=s.max_upload_bytes + 64_000,
        mode_fn=lambda: "live" if live else "mock",
    )

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "extraction"}

    @app.get("/ready")
    async def ready():
        return {
            "status": "ready",
            "mode": "live" if live else "mock",
            "ocr": "azure-di" if live else "mock",
            "di_configured": bool(s.di_endpoint and s.di_key.get_secret_value()),
            "model_id": s.di_model_id,
            "high_resolution": s.di_high_resolution,
            "prompt": PROMPT_VERSION,
            "limits": {"max_upload_mb": s.max_upload_mb, "max_pages": s.di_max_pages},
        }

    @app.post("/v1/extract", response_model=ExtractResponse)
    async def extract(file: UploadFile = File(...)) -> ExtractResponse:  # noqa: B008
        data = await file.read(s.max_upload_bytes + 1)
        kind, pages = sniff_and_validate(data, max_bytes=s.max_upload_bytes, max_pages=s.di_max_pages)
        log_event(logger, "extraction_started", file_type=kind, pages=pages, size_kb=len(data) // 1024)
        async with sem:
            if live:
                if not s.enable_live_azure:
                    raise ServiceError(ErrorCode.LIVE_DISABLED, "ENABLE_LIVE_AZURE is not true")
                await budget.reserve()
                layout = await ocr_engine.analyze(data)
            else:
                layout = await ocr_engine.analyze(data, kind)
            del data  # the original bytes are not kept beyond OCR
            form, report, mode = await extractor.extract(layout)
        log_event(
            logger,
            "extraction_completed",
            fields_filled=report.filled_fields,
            fields_warned=report.fields_with_warnings,
            fields_rejected=report.rejected_values,
            mode=mode,
        )
        return ExtractResponse(requestId=current_request_id(), mode=mode, data=form, validation=report)

    @app.get("/v1/metrics/summary")
    async def metrics_summary():
        return {"service": "extraction", "summary": metrics.summary()}

    return app
