"""Common FastAPI plumbing: correlation IDs, request-size limits, safe error envelopes, request metrics."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from shared.contracts.errors import ErrorBody, ErrorCode, ErrorResponse, ServiceError, message_for
from shared.observability.context import REQUEST_ID_HEADER, accept_request_id, request_id_var
from shared.observability.logging import log_event
from shared.observability.metrics import MetricsStore

logger = logging.getLogger("service")


def error_response(
    code: ErrorCode, *, detail: str = "", status: int | None = None, retry_after: float | None = None
) -> JSONResponse:
    from shared.contracts.errors import HTTP_STATUS

    body = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message_for(code, "en"),
            message_he=message_for(code, "he"),
            detail=detail[:200],
            requestId=request_id_var.get(),
        )
    )
    headers = {REQUEST_ID_HEADER: request_id_var.get()}
    if retry_after:
        headers["Retry-After"] = str(int(retry_after))
    return JSONResponse(
        body.model_dump(mode="json"), status_code=status or HTTP_STATUS[code], headers=headers
    )


class RequestContextMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, metrics: MetricsStore, max_body_bytes: int, mode_fn: Callable[[], str]):
        super().__init__(app)
        self.metrics = metrics
        self.max_body_bytes = max_body_bytes
        self.mode_fn = mode_fn

    async def dispatch(self, request: Request, call_next):
        rid = accept_request_id(request.headers.get(REQUEST_ID_HEADER))
        token = request_id_var.set(rid)
        start = time.perf_counter()
        route = request.url.path
        status = 500
        try:
            length = request.headers.get("content-length")
            if length is not None:
                try:
                    too_big = int(length) > self.max_body_bytes
                except ValueError:
                    too_big = True
                if too_big:
                    status = 413
                    return error_response(ErrorCode.PAYLOAD_TOO_LARGE)
            response = await call_next(request)
            status = response.status_code
            response.headers[REQUEST_ID_HEADER] = rid
            return response
        finally:
            latency = round((time.perf_counter() - start) * 1000, 1)
            if route not in ("/health", "/ready") and not route.endswith("/metrics/summary"):
                self.metrics.record(
                    "request",
                    route=route,
                    method=request.method,
                    status=status,
                    latency_ms=latency,
                    mode=self.mode_fn(),
                )
                log_event(
                    logger,
                    "request_completed",
                    route=route,
                    method=request.method,
                    status=status,
                    latency_ms=latency,
                )
            request_id_var.reset(token)


def install_common(
    app: FastAPI, *, metrics: MetricsStore, max_body_bytes: int, mode_fn: Callable[[], str]
) -> None:
    app.add_middleware(
        RequestContextMiddleware, metrics=metrics, max_body_bytes=max_body_bytes, mode_fn=mode_fn
    )

    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError):
        metrics.record("error", error_code=exc.code.value, mode=mode_fn())
        log_event(logger, "service_error", logging.WARNING, error_code=exc.code.value)
        if exc.code is ErrorCode.PRIVACY_BLOCKED:
            metrics.record("privacy_block", privacy_categories=exc.detail.split(","), mode=mode_fn())
        return error_response(exc.code, detail=exc.detail, retry_after=exc.retry_after)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        # Only field locations and error types — never the offending input values.
        locs = sorted(
            {".".join(str(p) for p in e.get("loc", ())[1:]) + f":{e.get('type')}" for e in exc.errors()}
        )
        metrics.record("error", error_code=ErrorCode.VALIDATION_ERROR.value, mode=mode_fn())
        return error_response(ErrorCode.VALIDATION_ERROR, detail=";".join(locs)[:200])

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log_event(logger, "unhandled_error", logging.ERROR, error_type=type(exc).__name__)
        metrics.record("error", error_code=ErrorCode.INTERNAL_ERROR.value, mode=mode_fn())
        return error_response(ErrorCode.INTERNAL_ERROR)
