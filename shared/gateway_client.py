"""Async HTTP client used by origin services to call the AI Gateway (pooled, bounded, correlated)."""

from __future__ import annotations

import httpx

from shared.contracts.errors import ErrorCode, ServiceError
from shared.contracts.gateway import (
    EmbeddingRequest,
    EmbeddingResponse,
    GatewayChatRequest,
    GatewayChatResponse,
)
from shared.observability.context import REQUEST_ID_HEADER, current_request_id


class GatewayClient:
    def __init__(
        self,
        base_url: str,
        *,
        token: str = "",
        timeout_s: float = 100.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            transport=transport,
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
        )
        self._token = token

    def _headers(self) -> dict[str, str]:
        h = {REQUEST_ID_HEADER: current_request_id() or ""}
        if self._token:
            h["X-Internal-Token"] = self._token
        return {k: v for k, v in h.items() if v}

    async def chat(self, req: GatewayChatRequest) -> GatewayChatResponse:
        data = await self._post("/internal/chat", req.model_dump(mode="json", exclude_none=True))
        return GatewayChatResponse.model_validate(data)

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResponse:
        data = await self._post("/internal/embeddings", req.model_dump(mode="json"))
        return EmbeddingResponse.model_validate(data)

    async def _post(self, path: str, body: dict) -> dict:
        try:
            resp = await self._client.post(path, json=body, headers=self._headers())
        except httpx.TimeoutException:
            raise ServiceError(ErrorCode.TIMEOUT, "gateway timeout") from None
        except httpx.HTTPError:
            raise ServiceError(ErrorCode.PROVIDER_UNAVAILABLE, "gateway unreachable") from None
        if resp.status_code >= 400:
            code = ErrorCode.INTERNAL_ERROR
            detail = ""
            try:
                err = resp.json()["error"]
                code = ErrorCode(err["code"])
                detail = err.get("detail", "")
            except (ValueError, KeyError, TypeError):
                pass
            retry_after = resp.headers.get("Retry-After")
            raise ServiceError(code, detail, retry_after=float(retry_after) if retry_after else None)
        return resp.json()

    async def get_json(self, path: str) -> dict:
        resp = await self._client.get(path, headers=self._headers())
        resp.raise_for_status()
        return resp.json()

    async def aclose(self) -> None:
        await self._client.aclose()
