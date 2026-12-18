"""Gateway orchestration: egress guard -> route -> budget -> bounded retries -> usage accounting."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any

from services.ai_gateway.app.budget import UsageLedger
from services.ai_gateway.app.config import GatewaySettings
from services.ai_gateway.app.pricing import estimate_chat_cost, estimate_embedding_cost
from services.ai_gateway.app.providers.base import ChatResult, Provider
from services.ai_gateway.app.router import decide
from shared.contracts.errors import ErrorCode, ServiceError
from shared.contracts.gateway import (
    AttemptInfo,
    EmbeddingRequest,
    EmbeddingResponse,
    GatewayChatRequest,
    GatewayChatResponse,
    Usage,
)
from shared.observability.logging import log_event
from shared.observability.metrics import MetricsStore
from shared.privacy import guard

logger = logging.getLogger("gateway")
TRANSIENT = {ErrorCode.RATE_LIMITED, ErrorCode.PROVIDER_UNAVAILABLE, ErrorCode.TIMEOUT}


def estimate_tokens(text: str) -> int:
    # Conservative offline estimate (no tokenizer download needed): ~3 chars/token covers Hebrew well.
    return max(1, len(text) // 3)


class GatewayCore:
    def __init__(self, s: GatewaySettings, provider: Provider, metrics: MetricsStore):
        self.s = s
        self.provider = provider
        self.metrics = metrics
        self.ledger = UsageLedger(s.ledger_path, s.live_max_requests, s.live_max_estimated_cost_usd)
        self.sem = asyncio.Semaphore(s.max_concurrency)

    def _guard(self, serialized: str, purpose: str) -> None:
        try:
            guard.enforce(serialized)
        except guard.PrivacyBlockedError as exc:
            self.metrics.record(
                "privacy_block", purpose=purpose, privacy_categories=exc.categories, mode=self.s.mode()
            )
            log_event(
                logger, "privacy_block", logging.WARNING, purpose=purpose, privacy_categories=exc.categories
            )
            raise

    def _check_live_allowed(self) -> None:
        if self.s.live and not self.s.enable_live_azure:
            raise ServiceError(ErrorCode.LIVE_DISABLED, "AI_MODE=live but ENABLE_LIVE_AZURE is not true")

    async def chat(self, req: GatewayChatRequest) -> GatewayChatResponse:
        self._check_live_allowed()
        serialized = guard.content_projection(req)
        self._guard(serialized, req.purpose.value)
        if estimate_tokens(serialized) > self.s.max_input_tokens:
            raise ServiceError(
                ErrorCode.PAYLOAD_TOO_LARGE, "input token estimate above GATEWAY_MAX_INPUT_TOKENS"
            )

        decision = decide(req.purpose, req.route)
        attempts: list[AttemptInfo] = []
        deadline = time.monotonic() + self.s.total_deadline_s
        result: ChatResult | None = None
        last_error: ServiceError | None = None

        for attempt in range(self.s.max_transient_retries + 1):
            if self.s.live:
                await self.ledger.reserve()
            t0 = time.perf_counter()
            try:
                async with self.sem:
                    remaining = max(1.0, deadline - time.monotonic())
                    result = await asyncio.wait_for(
                        self.provider.chat(decision.model_alias, req), timeout=remaining
                    )
                latency = int((time.perf_counter() - t0) * 1000)
                attempts.append(
                    AttemptInfo(
                        model_alias=decision.model_alias,
                        status="ok",
                        latency_ms=latency,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                    )
                )
                self._record_call(req.purpose.value, decision, attempt, "ok", latency, result)
                break
            except TimeoutError:
                last_error = ServiceError(ErrorCode.TIMEOUT, "gateway deadline")
            except ServiceError as exc:
                last_error = exc
            latency = int((time.perf_counter() - t0) * 1000)
            attempts.append(
                AttemptInfo(
                    model_alias=decision.model_alias,
                    status="error",
                    latency_ms=latency,
                    error_code=last_error.code.value,
                )
            )
            self._record_call(
                req.purpose.value, decision, attempt, "error", latency, None, last_error.code.value
            )
            if last_error.code not in TRANSIENT or attempt == self.s.max_transient_retries:
                raise last_error
            delay = self._backoff(attempt, last_error.retry_after)
            if time.monotonic() + delay >= deadline:
                raise last_error
            await asyncio.sleep(delay)

        assert result is not None
        cost = self._cost(decision.model_alias, attempts)
        if self.s.live:
            await self.ledger.record_cost(cost)
        return GatewayChatResponse(
            content=result.content,
            tool_calls=result.tool_calls,
            finish_reason=result.finish_reason,
            model_alias=decision.model_alias,
            route_reason=decision.reason,
            mode=self.s.mode(),  # type: ignore[arg-type]
            attempts=attempts,
            usage=Usage(
                input_tokens=_sum_or_none(a.input_tokens for a in attempts if a.status == "ok"),
                output_tokens=_sum_or_none(a.output_tokens for a in attempts if a.status == "ok"),
                estimated_cost_usd=cost,
                cost_status="mock" if not self.s.live else ("estimated" if cost is not None else "unknown"),
            ),
        )

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResponse:
        self._check_live_allowed()
        self._guard(guard.content_projection(req), f"embed:{req.purpose.value}")
        if self.s.live:
            await self.ledger.reserve()
        t0 = time.perf_counter()
        async with self.sem:
            res = await self.provider.embed(req.inputs)
        latency = int((time.perf_counter() - t0) * 1000)
        if len(res.vectors) != len(req.inputs):
            raise ServiceError(ErrorCode.PROVIDER_BAD_RESPONSE, "embedding count mismatch")
        dims = {len(v) for v in res.vectors}
        if len(dims) != 1 or any(not all(map(_finite, v)) for v in res.vectors):
            raise ServiceError(ErrorCode.PROVIDER_BAD_RESPONSE, "embedding vectors invalid")
        cost = estimate_embedding_cost(self.s, res.input_tokens) if self.s.live else None
        if self.s.live:
            await self.ledger.record_cost(cost)
        cost_status = "mock" if not self.s.live else ("estimated" if cost is not None else "unknown")
        self.metrics.record(
            "provider_call",
            purpose=f"embed:{req.purpose.value}",
            model_alias="embeddings",
            status="ok",
            latency_ms=latency,
            input_tokens=res.input_tokens,
            mode=self.s.mode(),
            cost_status=cost_status,
            estimated_cost_usd=cost,
            count=len(req.inputs),
        )
        return EmbeddingResponse(
            vectors=res.vectors,
            dimensions=dims.pop(),
            model_alias="embeddings",
            mode=self.s.mode(),  # type: ignore[arg-type]
            usage=Usage(input_tokens=res.input_tokens, estimated_cost_usd=cost, cost_status=cost_status),
        )  # type: ignore[arg-type]

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        if retry_after:
            return min(retry_after, 20.0)
        return min(8.0, (2**attempt) * 0.5) * (0.5 + random.random())

    def _cost(self, model_alias: str, attempts: list[AttemptInfo]) -> float | None:
        if not self.s.live:
            return None
        total = 0.0
        for a in attempts:
            if a.status != "ok":
                continue
            c = estimate_chat_cost(self.s, model_alias, a.input_tokens, a.output_tokens)
            if c is None:
                return None
            total += c
        return round(total, 8)

    def _record_call(
        self,
        purpose: str,
        decision: Any,
        attempt: int,
        status: str,
        latency: int,
        result: ChatResult | None,
        error_code: str | None = None,
    ) -> None:
        cost = (
            estimate_chat_cost(self.s, decision.model_alias, result.input_tokens, result.output_tokens)
            if (result and self.s.live)
            else None
        )
        fields = dict(
            purpose=purpose,
            model_alias=decision.model_alias,
            route_reason=decision.reason,
            escalated=decision.escalated,
            attempt=attempt,
            status=status,
            latency_ms=latency,
            input_tokens=result.input_tokens if result else None,
            output_tokens=result.output_tokens if result else None,
            error_code=error_code,
            mode=self.s.mode(),
            cost_status="mock" if not self.s.live else ("estimated" if cost is not None else "unknown"),
            estimated_cost_usd=cost,
        )
        self.metrics.record("provider_call", **fields)
        log_event(logger, "provider_call", **fields)


def _sum_or_none(values) -> int | None:
    vals = list(values)
    if not vals or any(v is None for v in vals):
        return None
    return sum(vals)


def _finite(x: float) -> bool:
    return x == x and x not in (float("inf"), float("-inf"))
