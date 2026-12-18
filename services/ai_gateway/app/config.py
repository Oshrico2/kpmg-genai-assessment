from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ai_mode: Literal["mock", "live"] = Field(default="mock", alias="AI_MODE")
    enable_live_azure: bool = Field(default=False, alias="ENABLE_LIVE_AZURE")

    endpoint: str = Field(default="", alias="AZURE_OPENAI_ENDPOINT")
    api_key: SecretStr = Field(default=SecretStr(""), alias="AZURE_OPENAI_API_KEY")
    api_version: str = Field(default="", alias="AZURE_OPENAI_API_VERSION")
    mini_deployment: str = Field(default="", alias="AZURE_OPENAI_CHAT_MINI_DEPLOYMENT")
    full_deployment: str = Field(default="", alias="AZURE_OPENAI_CHAT_FULL_DEPLOYMENT")
    embeddings_deployment: str = Field(default="", alias="AZURE_OPENAI_EMBEDDINGS_DEPLOYMENT")
    embeddings_endpoint: str = Field(default="", alias="AZURE_OPENAI_EMBEDDINGS_ENDPOINT")
    embeddings_api_key: SecretStr = Field(default=SecretStr(""), alias="AZURE_OPENAI_EMBEDDINGS_API_KEY")
    structured_output_mode: Literal["json_schema", "json_object"] = Field(
        default="json_schema", alias="STRUCTURED_OUTPUT_MODE"
    )

    live_max_requests: int = Field(default=0, alias="LIVE_MAX_REQUESTS")
    live_max_estimated_cost_usd: float | None = Field(default=None, alias="LIVE_MAX_ESTIMATED_COST_USD")
    price_mini_in: float | None = Field(default=None, alias="PRICE_MINI_INPUT_PER_1M")
    price_mini_out: float | None = Field(default=None, alias="PRICE_MINI_OUTPUT_PER_1M")
    price_full_in: float | None = Field(default=None, alias="PRICE_FULL_INPUT_PER_1M")
    price_full_out: float | None = Field(default=None, alias="PRICE_FULL_OUTPUT_PER_1M")
    price_embeddings: float | None = Field(default=None, alias="PRICE_EMBEDDINGS_PER_1M")

    internal_token: SecretStr = Field(default=SecretStr(""), alias="GATEWAY_INTERNAL_TOKEN")
    ledger_path: str = Field(default="var/ledger/usage_ledger.json", alias="USAGE_LEDGER_PATH")
    metrics_dir: str = Field(default="var/metrics", alias="METRICS_DIR")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    max_input_tokens: int = Field(default=12_000, alias="GATEWAY_MAX_INPUT_TOKENS")
    max_concurrency: int = Field(default=16, alias="GATEWAY_MAX_CONCURRENCY")
    request_timeout_s: float = Field(default=45.0, alias="GATEWAY_REQUEST_TIMEOUT_S")
    total_deadline_s: float = Field(default=90.0, alias="GATEWAY_TOTAL_DEADLINE_S")
    max_transient_retries: int = Field(default=2, alias="GATEWAY_MAX_RETRIES")

    @field_validator(
        "live_max_estimated_cost_usd",
        "price_mini_in",
        "price_mini_out",
        "price_full_in",
        "price_full_out",
        "price_embeddings",
        mode="before",
    )
    @classmethod
    def _empty_to_none(cls, v):
        return None if v in ("", None) else v

    @field_validator("live_max_requests", mode="before")
    @classmethod
    def _empty_to_zero(cls, v):
        return 0 if v in ("", None) else v

    @property
    def live(self) -> bool:
        return self.ai_mode == "live"

    def mode(self) -> str:
        return "live" if self.live else "mock"


@lru_cache
def get_settings() -> GatewaySettings:
    return GatewaySettings()
