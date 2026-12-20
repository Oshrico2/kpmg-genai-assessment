"""Shared UI helpers: bilingual strings, RTL/LTR styling, service URLs, safe service calls."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
import streamlit as st


def _dotenv() -> dict[str, str]:
    """UI wiring values from the local .env (the FastAPI services read the same file through pydantic-settings)."""
    out: dict[str, str] = {}
    try:
        lines = (Path(__file__).resolve().parent.parent / ".env").read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and not key.lstrip().startswith("#"):
            out[key.strip()] = value.strip().strip("'\"")
    return out


_ENV = _dotenv()


def _setting(name: str, default: str) -> str:
    """Process environment first, then .env, then the default (empty values count as unset)."""
    return os.getenv(name) or _ENV.get(name) or default


EXTRACTION_URL = _setting("EXTRACTION_URL", "http://127.0.0.1:8001")
CHAT_INTERNAL_URL = _setting("CHAT_INTERNAL_URL", "http://127.0.0.1:8002")
CHAT_PUBLIC_URL = _setting("CHAT_PUBLIC_URL", "http://localhost:8002")
GATEWAY_URL = _setting("GATEWAY_URL", "http://127.0.0.1:8003")
GATEWAY_TOKEN = _setting("GATEWAY_INTERNAL_TOKEN", "")
# Interface language on first load ("en" or "he"); the user can switch at any time in the sidebar / chat header.
DEFAULT_LANG = "he" if _setting("UI_DEFAULT_LANG", "en").strip().lower() == "he" else "en"

S: dict[str, dict[str, str]] = {
    "app_title": {"en": "KPMG GenAI Assessment", "he": "מטלת GenAI — KPMG"},
    "nav_overview": {"en": "Overview", "he": "סקירה"},
    "nav_extract": {"en": "Document Extraction", "he": "חילוץ מסמכים"},
    "nav_chat": {"en": "Healthcare Chat", "he": "צ׳אט שירותי בריאות"},
    "nav_obs": {"en": "AI Observability", "he": "ניטור AI"},
    "nav_eval": {"en": "Evaluation Report", "he": "דוח הערכה"},
    "language": {"en": "Language", "he": "שפה"},
    "mock_banner": {
        "en": "MOCK MODE — deterministic offline adapters. Outputs demonstrate the workflow, not model quality.",
        "he": "מצב MOCK — מתאמים דטרמיניסטיים ללא רשת. הפלט מדגים את התהליך, לא את איכות המודל.",
    },
    "live_banner": {
        "en": "LIVE MODE — real Azure calls (budget-capped).",
        "he": "מצב חי — קריאות Azure אמיתיות (בתקציב מוגבל).",
    },
    "unknown_mode": {
        "en": "Mode unknown — services unreachable.",
        "he": "המצב אינו ידוע — השירותים אינם זמינים.",
    },
}


def lang() -> str:
    return st.session_state.get("ui_lang", DEFAULT_LANG)  # UI preference only — never chat data


def t(key: str) -> str:
    entry = S.get(key, {})
    return entry.get(lang(), entry.get("en", key))


def tr(en: str, he: str) -> str:
    return he if lang() == "he" else en


def apply_direction() -> None:
    rtl = lang() == "he"
    st.markdown(
        f"""<style>
        .stMainBlockContainer, [data-testid="stSidebarContent"] {{ direction: {"rtl" if rtl else "ltr"}; }}
        .stMainBlockContainer pre, .stMainBlockContainer code, [data-testid="stJson"] {{ direction: ltr; text-align: left; }}
        h1, h2, h3 {{ color: #00338d; }}
        .kpi {{ border:1px solid #d9dee5; border-radius:10px; padding:10px 14px; background:#fff; }}
        </style>""",
        unsafe_allow_html=True,  # static CSS only; no user-supplied content
    )


def get_json(
    url: str, *, headers: dict[str, str] | None = None, timeout: float = 3.0
) -> dict[str, Any] | None:
    try:
        r = httpx.get(url, timeout=timeout, headers=headers or {})
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def service_status() -> dict[str, dict[str, Any] | None]:
    gw_headers = {"X-Internal-Token": GATEWAY_TOKEN} if GATEWAY_TOKEN else None
    return {
        "extraction": get_json(f"{EXTRACTION_URL}/ready"),
        "chat": get_json(f"{CHAT_INTERNAL_URL}/ready"),
        "ai_gateway": get_json(f"{GATEWAY_URL}/ready", headers=gw_headers),
    }


def mode_banner(status: dict[str, dict[str, Any] | None] | None = None) -> str:
    status = status or service_status()
    gw = status.get("ai_gateway") or {}
    mode = gw.get("mode")
    if mode == "live":
        st.success(t("live_banner"))
    elif mode == "mock":
        st.warning(t("mock_banner"))
    else:
        st.error(t("unknown_mode"))
    return mode or "unknown"
