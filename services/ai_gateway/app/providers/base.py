from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from shared.contracts.gateway import GatewayChatRequest, ToolCall


@dataclass
class ChatResult:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass
class EmbedResult:
    vectors: list[list[float]]
    input_tokens: int | None = None


class Provider(Protocol):
    name: str

    async def chat(self, model_alias: str, request: GatewayChatRequest) -> ChatResult: ...

    async def embed(self, inputs: list[str]) -> EmbedResult: ...

    async def aclose(self) -> None: ...


# Test hook: called with (operation, final_kwargs) immediately before the SDK call / mock execution.
PayloadTap = Any
