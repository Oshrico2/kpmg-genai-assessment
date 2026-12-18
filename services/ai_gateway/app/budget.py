"""Single-instance live budget guard backed by a small local ledger file.

Protects against unbounded billed usage in demos/evals. It is NOT an organization-wide or multi-replica budget
(that would need shared atomic storage, deliberately out of scope).
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from shared.contracts.errors import ErrorCode, ServiceError


class UsageLedger:
    def __init__(self, path: str, max_requests: int, max_cost_usd: float | None):
        self.path = Path(path)
        self.max_requests = max_requests
        self.max_cost_usd = max_cost_usd
        self._lock = asyncio.Lock()
        self.state = {"live_requests": 0, "estimated_cost_usd": 0.0, "unknown_cost_calls": 0, "updated": None}
        try:
            if self.path.exists():
                self.state.update(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass

    async def reserve(self) -> None:
        """Reserve one live provider attempt or raise BUDGET_EXCEEDED (checked BEFORE the call)."""
        async with self._lock:
            if self.max_requests <= 0 or self.state["live_requests"] >= self.max_requests:
                raise ServiceError(ErrorCode.BUDGET_EXCEEDED, "live request cap reached or not configured")
            if self.max_cost_usd is not None and self.state["estimated_cost_usd"] >= self.max_cost_usd:
                raise ServiceError(ErrorCode.BUDGET_EXCEEDED, "estimated cost cap reached")
            self.state["live_requests"] += 1
            self._persist()

    async def record_cost(self, cost: float | None) -> None:
        async with self._lock:
            if cost is None:
                self.state["unknown_cost_calls"] += 1
            else:
                self.state["estimated_cost_usd"] = round(self.state["estimated_cost_usd"] + cost, 6)
            self._persist()

    def remaining(self) -> int:
        return max(0, self.max_requests - int(self.state["live_requests"]))

    def _persist(self) -> None:
        self.state["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass
