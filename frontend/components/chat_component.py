"""Declares the browser-memory chat component from an importable module (required by Streamlit's registry)."""

from __future__ import annotations

from pathlib import Path

import streamlit.components.v1 as components

_chat_browser = components.declare_component(
    "chat_browser", path=str(Path(__file__).resolve().parent / "chat_browser")
)


def chat_browser(*, chat_url: str, locale: str, key: str = "chat_browser_v1") -> None:
    # Stable key + constant args => iframe not remounted on reruns. No value is ever returned to Python.
    _chat_browser(chat_url=chat_url, locale=locale, key=key, default=None)
