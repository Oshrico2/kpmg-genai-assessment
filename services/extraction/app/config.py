from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ExtractionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ai_mode: Literal["mock", "live"] = Field(default="mock", alias="AI_MODE")
    enable_live_azure: bool = Field(default=False, alias="ENABLE_LIVE_AZURE")
    di_endpoint: str = Field(default="", alias="AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT")
    di_key: SecretStr = Field(default=SecretStr(""), alias="AZURE_DOCUMENT_INTELLIGENCE_API_KEY")
    di_api_version: str = Field(default="", alias="AZURE_DOCUMENT_INTELLIGENCE_API_VERSION")
    di_model_id: str = Field(default="prebuilt-layout", alias="AZURE_DOCUMENT_INTELLIGENCE_MODEL_ID")
    # Document Intelligence add-on "ocrHighResolution" (billed per page on top of layout). Enabled because it was
    # measured: on the 3 supplied sample PDFs every text value became readable (83/83 vs 79/83 - the phone digit
    # boxes), with no change on 3 JPG scans (79/80 both). See docs/EVALUATION.md; set false to use plain layout.
    di_high_resolution: bool = Field(default=True, alias="AZURE_DOCUMENT_INTELLIGENCE_HIGH_RES")
    di_max_pages: int = Field(default=4, alias="EXTRACTION_MAX_PAGES")
    max_upload_mb: float = Field(default=10.0, alias="EXTRACTION_MAX_UPLOAD_MB")
    live_max_ocr_requests: int = Field(default=0, alias="LIVE_MAX_OCR_REQUESTS")

    gateway_url: str = Field(default="http://127.0.0.1:8003", alias="GATEWAY_URL")
    gateway_token: SecretStr = Field(default=SecretStr(""), alias="GATEWAY_INTERNAL_TOKEN")
    metrics_dir: str = Field(default="var/metrics", alias="METRICS_DIR")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    max_concurrent: int = Field(default=8, alias="EXTRACTION_MAX_CONCURRENT")

    @property
    def max_upload_bytes(self) -> int:
        return int(self.max_upload_mb * 1024 * 1024)


@lru_cache
def get_settings() -> ExtractionSettings:
    return ExtractionSettings()
