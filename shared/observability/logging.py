"""Structured JSON logs with an explicit field allowlist.

Only keys in ``ALLOWED_FIELDS`` are emitted, and only scalar values. Message text, profile values, OCR text, prompts,
tool arguments/results, embeddings, request bodies, headers and raw exception messages are never logged.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any

from shared.observability.context import current_request_id

ALLOWED_FIELDS = frozenset(
    {
        "event",
        "service",
        "request_id",
        "route",
        "method",
        "status",
        "latency_ms",
        "error_code",
        "error_type",
        "purpose",
        "stage",
        "model_alias",
        "route_reason",
        "attempt",
        "attempts",
        "retries",
        "input_tokens",
        "output_tokens",
        "cost_status",
        "estimated_cost_usd",
        "mode",
        "phase",
        "tool_name",
        "tool_result",
        "tool_rounds",
        "privacy_categories",
        "refs_count",
        "rag_results",
        "rag_top_score",
        "file_type",
        "pages",
        "size_kb",
        "ocr_lines",
        "ocr_warnings",
        "fields_filled",
        "fields_warned",
        "fields_rejected",
        "escalated",
        "locale",
        "history_len",
        "transition",
        "count",
        "budget_remaining",
        "dimensions",
        "reason",
    }
)
_MAX_STR = 120


def _safe_value(value: Any) -> Any:
    if isinstance(value, bool | int | float) or value is None:
        return value
    if isinstance(value, list | tuple):
        return [_safe_value(v) for v in value[:20] if isinstance(v, str | int | float | bool)]
    return str(value)[:_MAX_STR]


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "service": self.service,
            "logger": record.name,
            "request_id": current_request_id() or None,
        }
        fields = getattr(record, "safe_fields", None)
        if isinstance(fields, dict):
            for k, v in fields.items():
                if k in ALLOWED_FIELDS:
                    payload[k] = _safe_value(v)
        else:
            # Non-structured records (third-party libs) -> only the event name, never their message/args.
            payload["event"] = "library_log"
        if record.exc_info and record.exc_info[0] is not None:
            payload["error_type"] = record.exc_info[0].__name__  # type only, never the message
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(service: str, level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # Silence noisy SDK/HTTP debug logging that could include request details.
    for name in (
        "openai",
        "httpx",
        "httpcore",
        "azure",
        "azure.core.pipeline.policies.http_logging_policy",
        "urllib3",
        "uvicorn.access",
        "multipart",
    ):
        logging.getLogger(name).setLevel(logging.WARNING)


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, event, extra={"safe_fields": {"event": event, **fields}})
