from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ChatSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    gateway_url: str = Field(default="http://127.0.0.1:8003", alias="GATEWAY_URL")
    gateway_token: SecretStr = Field(default=SecretStr(""), alias="GATEWAY_INTERNAL_TOKEN")
    cors_origins: str = Field(
        default="http://localhost:8501,http://127.0.0.1:8501", alias="CHAT_CORS_ORIGINS"
    )
    state_secret: SecretStr = Field(default=SecretStr(""), alias="CHAT_STATE_SECRET")
    # Unset -> chosen from AI_MODE (the same .env the Gateway reads): live -> knowledge/index_live, else knowledge/index.
    # A mock index with a live Gateway (or vice versa) is refused at query time and reported by /ready.
    index_dir_override: str = Field(default="", alias="KNOWLEDGE_INDEX_DIR")
    ai_mode: str = Field(default="mock", alias="AI_MODE")
    # "valid 9-digit number" (assignment): any 9 digits by default; true also enforces the Israeli check digit
    strict_id_checksum: bool = Field(default=False, alias="CHAT_STRICT_ID_CHECKSUM")
    # Model for the collection phase: "full" (GPT-4o) or "mini" (GPT-4o mini, escalating to GPT-4o after a tool
    # error or an unapplied value). Measured head-to-head on the unlabelled-answer scenarios (live, 3 cases, once
    # each): both stored every field, but mini needed a GPT-4o rescue round in 2 of 3 cases (9 calls vs 6, slower),
    # so GPT-4o is the default. Q&A stays on mini with a grounding check. See docs/EVALUATION.md.
    collect_model: Literal["mini", "full"] = Field(default="full", alias="CHAT_COLLECT_MODEL")
    rag_top_k: int = Field(default=4, alias="RAG_TOP_K")
    # After retrieval, add the remaining services of the best hit's category for the user's plan (complete answers
    # to broad questions; at most MAX_CATEGORY_SIBLINGS extra short records).
    rag_expand_category: bool = Field(default=True, alias="RAG_EXPAND_CATEGORY")
    # Cosine thresholds differ by embedding space: mock trigram vectors vs ADA 002 (calibrate with evals).
    rag_threshold_mock: float = Field(default=0.10, alias="RAG_THRESHOLD_MOCK")
    rag_threshold_live: float = Field(
        default=0.765, alias="RAG_THRESHOLD_LIVE"
    )  # calibrated, see EVALUATION.md
    metrics_dir: str = Field(default="var/metrics", alias="METRICS_DIR")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    max_body_bytes: int = Field(default=256_000, alias="CHAT_MAX_BODY_BYTES")
    max_concurrent_turns: int = Field(default=64, alias="CHAT_MAX_CONCURRENT_TURNS")

    @property
    def index_dir(self) -> str:
        if self.index_dir_override.strip():
            return self.index_dir_override.strip()
        return "knowledge/index_live" if self.ai_mode.strip().lower() == "live" else "knowledge/index"

    def origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip() and o.strip() != "*"]


@lru_cache
def get_settings() -> ChatSettings:
    return ChatSettings()
