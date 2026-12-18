"""Bounded, sanitized local metrics.

Each service appends allowlisted event records to ``<METRICS_DIR>/<service>.jsonl`` (size-capped rotation) and keeps
an in-memory ring buffer. No user content is ever recorded. ``summarize`` aggregates for the observability page.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any

from shared.observability.logging import ALLOWED_FIELDS, _safe_value

MAX_FILE_BYTES = 2_000_000
RING_SIZE = 5_000


class MetricsStore:
    def __init__(self, service: str, directory: str | None = None):
        self.service = service
        self.dir = Path(directory or os.getenv("METRICS_DIR", "var/metrics"))
        self.path = self.dir / f"{service}.jsonl"
        self._ring: deque[dict[str, Any]] = deque(maxlen=RING_SIZE)
        self._lock = threading.Lock()
        self._file_ok = True
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._load_existing()
        except OSError:
            self._file_ok = False

    def _load_existing(self) -> None:
        if self.path.exists():
            with self.path.open(encoding="utf-8") as fh:
                for line in fh:
                    try:
                        self._ring.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue

    def record(self, kind: str, **fields: Any) -> None:
        rec = {"ts": round(time.time(), 3), "service": self.service, "kind": kind}
        rec.update({k: _safe_value(v) for k, v in fields.items() if k in ALLOWED_FIELDS})
        with self._lock:
            self._ring.append(rec)
            if not self._file_ok:
                return
            try:
                if self.path.exists() and self.path.stat().st_size > MAX_FILE_BYTES:
                    self.path.replace(self.path.with_suffix(".jsonl.1"))
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                self._file_ok = False

    def records(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._ring)

    def summary(self) -> dict[str, Any]:
        return summarize(self.records())


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, round(q * (len(s) - 1))))
    return round(s[idx], 1)


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    requests = [r for r in records if r.get("kind") == "request"]
    calls = [r for r in records if r.get("kind") == "provider_call"]
    lat = [float(r["latency_ms"]) for r in requests if isinstance(r.get("latency_ms"), int | float)]
    call_lat = [float(r["latency_ms"]) for r in calls if isinstance(r.get("latency_ms"), int | float)]
    in_tok = [r["input_tokens"] for r in calls if isinstance(r.get("input_tokens"), int)]
    out_tok = [r["output_tokens"] for r in calls if isinstance(r.get("output_tokens"), int)]
    costs = [r["estimated_cost_usd"] for r in calls if isinstance(r.get("estimated_cost_usd"), int | float)]
    unknown_cost = sum(1 for r in calls if r.get("cost_status") == "unknown")
    return {
        "records": len(records),
        "modes": dict(Counter(str(r.get("mode")) for r in records if r.get("mode"))),
        "requests": {
            "count": len(requests),
            "by_route": dict(Counter(str(r.get("route")) for r in requests)),
            "by_status": dict(Counter(str(r.get("status")) for r in requests)),
            "p50_ms": _pct(lat, 0.5),
            "p95_ms": _pct(lat, 0.95),
        },
        "provider_calls": {
            "count": len(calls),
            "by_model": dict(Counter(str(r.get("model_alias")) for r in calls)),
            "by_purpose": dict(Counter(str(r.get("purpose")) for r in calls)),
            "by_status": dict(Counter(str(r.get("status")) for r in calls)),
            "route_reasons": dict(
                Counter(str(r.get("route_reason")) for r in calls if r.get("route_reason"))
            ),
            "escalations": sum(1 for r in calls if r.get("escalated")),
            "p50_ms": _pct(call_lat, 0.5),
            "p95_ms": _pct(call_lat, 0.95),
            "input_tokens": sum(in_tok) if in_tok else None,
            "output_tokens": sum(out_tok) if out_tok else None,
            "estimated_cost_usd": round(sum(costs), 6) if costs else None,
            "calls_with_unknown_cost": unknown_cost,
        },
        "errors": dict(Counter(str(r.get("error_code")) for r in records if r.get("error_code"))),
        "privacy_blocks": sum(1 for r in records if r.get("kind") == "privacy_block"),
        "tools": dict(
            Counter(
                f"{r.get('tool_name')}:{r.get('tool_result')}" for r in records if r.get("kind") == "tool"
            )
        ),
        "rag": {
            "queries": sum(1 for r in records if r.get("kind") == "rag"),
            "mean_results": _mean([r.get("rag_results") for r in records if r.get("kind") == "rag"]),
            "mean_top_score": _mean([r.get("rag_top_score") for r in records if r.get("kind") == "rag"]),
        },
        "ocr_warnings": sum(
            int(r.get("ocr_warnings") or 0) for r in records if r.get("kind") == "extraction"
        ),
    }


def _mean(vals: list[Any]) -> float | None:
    nums = [float(v) for v in vals if isinstance(v, int | float)]
    return round(sum(nums) / len(nums), 3) if nums else None
