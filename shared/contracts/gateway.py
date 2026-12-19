"""Internal contract between origin services (Extraction, Chat) and the AI Gateway.

Every payload here must already be sanitized by the origin service. The Gateway re-checks it (fail closed).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_MESSAGES = 40
MAX_MESSAGE_CHARS = 24_000
MAX_TOOLS = 8


class Purpose(StrEnum):
    EXTRACT = "extract"
    COLLECT_USER = "collect_user"
    QA = "qa"
    PREFLIGHT = "preflight"


class EmbeddingPurpose(StrEnum):
    KB_INDEX = "kb_index"
    QUERY = "query"
    PREFLIGHT = "preflight"


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=128)
    name: str = Field(max_length=64, pattern=r"^[a-zA-Z0-9_]+$")
    arguments: str = Field(max_length=8_000)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = Field(default=None, max_length=MAX_MESSAGE_CHARS)
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = Field(default=None, max_length=128)


class ToolDef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=64, pattern=r"^[a-zA-Z0-9_]+$")
    description: str = Field(max_length=2_000)
    parameters: dict[str, Any]


class RouteHint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complexity: Literal["routine", "complex"] = "routine"
    # Evaluation/preflight override. "smart" is the production policy; the others exist for model comparison.
    strategy: Literal["smart", "mini_only", "full_only"] = "smart"
    # Origin service may request ONE escalation with a structured reason; the Gateway enforces policy.
    escalate: bool = False
    escalation_reason: (
        Literal[
            "schema_invalid",
            "evidence_unmapped",
            "tool_protocol_error",
            "unapplied_user_values",
            "ungrounded_answer",
        ]
        | None
    ) = None


class GatewayChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: Purpose
    messages: list[Message] = Field(min_length=1, max_length=MAX_MESSAGES)
    tools: list[ToolDef] | None = Field(default=None, max_length=MAX_TOOLS)
    tool_choice: Literal["auto", "none", "required"] | None = None
    response_format: dict[str, Any] | None = None
    max_output_tokens: int = Field(default=800, ge=1, le=4_000)
    temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    route: RouteHint = Field(default_factory=RouteHint)
    prompt_version: str = Field(default="", max_length=40)


class AttemptInfo(BaseModel):
    model_alias: str
    status: str
    latency_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    error_code: str | None = None


class Usage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost_usd: float | None = None
    cost_status: Literal["estimated", "unknown", "mock"] = "unknown"


class GatewayChatResponse(BaseModel):
    content: str | None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: str | None = None
    model_alias: str
    route_reason: str
    mode: Literal["mock", "live"]
    attempts: list[AttemptInfo]
    usage: Usage


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: EmbeddingPurpose
    inputs: list[str] = Field(min_length=1, max_length=64)


class EmbeddingResponse(BaseModel):
    vectors: list[list[float]]
    dimensions: int
    model_alias: str
    mode: Literal["mock", "live"]
    usage: Usage
