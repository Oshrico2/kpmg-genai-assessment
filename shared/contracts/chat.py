"""Browser-owned chat state envelope (Part 2). Everything here is untrusted client input and re-validated."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_HISTORY = 40
MAX_USER_MESSAGE = 2_000
MAX_HISTORY_ITEM = 4_000

Phase = Literal["collect", "review", "qa"]
Locale = Literal["he", "en"]
Hmo = Literal["maccabi", "meuhedet", "clalit"]
Tier = Literal["gold", "silver", "bronze"]
Gender = Literal["male", "female", "other"]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    firstName: str = Field(default="", max_length=80)
    lastName: str = Field(default="", max_length=80)
    idNumber: str = Field(default="", max_length=20)
    gender: Gender | None = None
    age: int | None = Field(default=None, strict=True)
    hmo: Hmo | None = None
    cardNumber: str = Field(default="", max_length=20)
    tier: Tier | None = None


class HistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(max_length=MAX_HISTORY_ITEM)
    phase: Phase = "collect"


class ReviewSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    token: str = Field(max_length=128)


class ChatState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phase: Phase = "collect"
    profile: Profile = Field(default_factory=Profile)
    history: list[HistoryItem] = Field(default_factory=list, max_length=MAX_HISTORY)
    profileRevision: int = Field(default=0, ge=0, le=10_000)
    review: ReviewSnapshot | None = None
    confirmation: Confirmation | None = None


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: ChatState = Field(default_factory=ChatState)
    event: Literal["message", "confirm"] = "message"
    message: str | None = Field(default=None, max_length=MAX_USER_MESSAGE)
    reviewRevision: int | None = Field(default=None, ge=0)
    locale: Locale = "he"


class SourceRef(BaseModel):
    id: str
    file: str
    category: str
    service: str
    service_en: str = ""  # English label of the service (the knowledge base is Hebrew); "" if none
    hmo: str | None = None
    tier: str | None = None
    score: float | None = None


class PresentationEvent(BaseModel):
    type: Literal["show_review", "phase_changed", "profile_invalidated", "notice"]
    revision: int | None = None
    phase: Phase | None = None
    code: str | None = None


class ChatResponse(BaseModel):
    requestId: str
    mode: Literal["mock", "live"]
    reply: str
    state: ChatState
    sources: list[SourceRef] = Field(default_factory=list)
    events: list[PresentationEvent] = Field(default_factory=list)
    fieldStatus: dict[str, str] = Field(default_factory=dict)
