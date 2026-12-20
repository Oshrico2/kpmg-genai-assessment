"""Native Azure OpenAI adapter (openai.AsyncAzureOpenAI). The ONLY place that talks to Azure OpenAI."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import openai
from openai import AsyncAzureOpenAI

from services.ai_gateway.app.config import GatewaySettings
from services.ai_gateway.app.providers.base import ChatResult, EmbedResult
from shared.contracts.errors import ErrorCode, ServiceError
from shared.contracts.gateway import GatewayChatRequest, Message, ToolCall


def to_openai_messages(messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        d: dict[str, Any] = {"role": m.role, "content": m.content}
        if m.tool_calls:
            d["tool_calls"] = [
                {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}}
                for tc in m.tool_calls
            ]
        if m.role == "tool":
            d["tool_call_id"] = m.tool_call_id
        out.append(d)
    return out


def map_provider_error(exc: Exception) -> ServiceError:
    """Map SDK exceptions to stable codes. Never include the provider message (may echo request content)."""
    if isinstance(exc, openai.RateLimitError):
        retry_after = None
        try:
            retry_after = float(exc.response.headers.get("retry-after", "") or 0) or None
        except (ValueError, AttributeError):
            retry_after = None
        return ServiceError(ErrorCode.RATE_LIMITED, "provider 429", retry_after=retry_after)
    if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
        return ServiceError(ErrorCode.PROVIDER_AUTH, "check AZURE_OPENAI_API_KEY / endpoint")
    if isinstance(exc, openai.NotFoundError):
        return ServiceError(ErrorCode.PROVIDER_NOT_FOUND, "check deployment name / API version")
    if isinstance(exc, openai.APITimeoutError):
        return ServiceError(ErrorCode.TIMEOUT, "provider timeout")
    if isinstance(exc, openai.BadRequestError):
        if _is_content_filter(exc):
            # Azure's content safety / prompt-shield verdict on the request: not a malformed call and not retryable.
            return ServiceError(ErrorCode.CONTENT_FILTERED, "provider content filter (400)")
        return ServiceError(ErrorCode.PROVIDER_BAD_RESPONSE, "provider rejected request (400)")
    if isinstance(exc, openai.InternalServerError | openai.APIConnectionError):
        return ServiceError(ErrorCode.PROVIDER_UNAVAILABLE, "provider 5xx/connection")
    return ServiceError(ErrorCode.PROVIDER_UNAVAILABLE, type(exc).__name__)


class AzureOpenAIProvider:
    name = "azure"

    def __init__(self, s: GatewaySettings, tap: Callable[[str, dict[str, Any]], None] | None = None):
        self.s = s
        self.tap = tap
        self.deployments = {"mini": s.mini_deployment, "full": s.full_deployment}
        # openai>=3 ships its own HTTP stack (httpx2): use the SDK's Timeout type, not httpx.Timeout.
        timeout = openai.Timeout(s.request_timeout_s, connect=10.0)
        # max_retries=0: retries are owned by the Gateway (bounded, Retry-After aware, counted in the budget).
        self.client = AsyncAzureOpenAI(
            azure_endpoint=s.endpoint,
            api_key=s.api_key.get_secret_value(),
            api_version=s.api_version,
            timeout=timeout,
            max_retries=0,
        )
        emb_endpoint = s.embeddings_endpoint or s.endpoint
        emb_key = s.embeddings_api_key.get_secret_value() or s.api_key.get_secret_value()
        self.emb_client = (
            self.client
            if emb_endpoint == s.endpoint and emb_key == s.api_key.get_secret_value()
            else AsyncAzureOpenAI(
                azure_endpoint=emb_endpoint,
                api_key=emb_key,
                api_version=s.api_version,
                timeout=timeout,
                max_retries=0,
            )
        )
        self._structured_mode = s.structured_output_mode

    async def chat(self, model_alias: str, request: GatewayChatRequest) -> ChatResult:
        kwargs: dict[str, Any] = {
            "model": self.deployments[model_alias],
            "messages": to_openai_messages(request.messages),
            "temperature": request.temperature,
            "max_tokens": request.max_output_tokens,
        }
        if request.tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in request.tools
            ]
            kwargs["tool_choice"] = request.tool_choice or "auto"
            kwargs["parallel_tool_calls"] = False
        if request.response_format:
            kwargs["response_format"] = self._response_format(request.response_format)
        if self.tap:
            self.tap("chat", kwargs)
        try:
            resp = await self.client.chat.completions.create(**kwargs)
        except openai.BadRequestError as exc:
            # Deployed model/API version may not support json_schema structured outputs: downgrade ONCE to
            # native JSON mode; the origin service still validates strictly with Pydantic.
            if (
                "response_format" in kwargs
                and self._structured_mode == "json_schema"
                and _mentions_format(exc)
            ):
                self._structured_mode = "json_object"
                kwargs["response_format"] = {"type": "json_object"}
                if self.tap:
                    self.tap("chat", kwargs)
                try:
                    resp = await self.client.chat.completions.create(**kwargs)
                except Exception as exc2:
                    raise map_provider_error(exc2) from None
            else:
                raise map_provider_error(exc) from None
        except Exception as exc:
            raise map_provider_error(exc) from None

        if not resp.choices:
            raise ServiceError(ErrorCode.PROVIDER_BAD_RESPONSE, "no choices")
        choice = resp.choices[0]
        if (
            choice.finish_reason == "content_filter"
        ):  # the completion itself was withheld or cut by the filter
            raise ServiceError(ErrorCode.CONTENT_FILTERED, "provider content filter (completion)")
        calls = [
            ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments or "{}")
            for tc in (choice.message.tool_calls or [])
            if getattr(tc, "function", None) is not None
        ]
        usage = resp.usage
        return ChatResult(
            content=choice.message.content,
            tool_calls=calls,
            finish_reason=choice.finish_reason,
            input_tokens=getattr(usage, "prompt_tokens", None) if usage else None,
            output_tokens=getattr(usage, "completion_tokens", None) if usage else None,
        )

    def _response_format(self, rf: dict[str, Any]) -> dict[str, Any]:
        if self._structured_mode == "json_object" or rf.get("type") == "json_object":
            return {"type": "json_object"}
        return rf

    async def embed(self, inputs: list[str]) -> EmbedResult:
        kwargs = {"model": self.s.embeddings_deployment, "input": inputs}
        if self.tap:
            self.tap("embeddings", kwargs)
        try:
            resp = await self.emb_client.embeddings.create(**kwargs)
        except Exception as exc:
            raise map_provider_error(exc) from None
        vectors = [list(map(float, d.embedding)) for d in sorted(resp.data, key=lambda d: d.index)]
        usage = getattr(resp, "usage", None)
        return EmbedResult(
            vectors=vectors, input_tokens=getattr(usage, "prompt_tokens", None) if usage else None
        )

    async def aclose(self) -> None:
        await self.client.close()
        if self.emb_client is not self.client:
            await self.emb_client.close()


def _is_content_filter(exc: Exception) -> bool:
    """True for Azure OpenAI's content-filter rejection. Only the provider's error CODE is inspected."""
    if getattr(exc, "code", None) == "content_filter":
        return True
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        return False
    inner = body.get("innererror") if isinstance(body.get("innererror"), dict) else {}
    codes = {str(body.get("code", "")).lower(), str(inner.get("code", "")).lower()}
    return bool(codes & {"content_filter", "responsibleaipolicyviolation"})


def _mentions_format(exc: Exception) -> bool:
    try:
        body = json.dumps(getattr(exc, "body", None) or {}).lower()
    except (TypeError, ValueError):
        body = ""
    return "response_format" in body or "json_schema" in body
