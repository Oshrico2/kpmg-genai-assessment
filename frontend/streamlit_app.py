"""Unified Streamlit UI for both assignment parts. Run: streamlit run frontend/streamlit_app.py"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from frontend.ui import DEFAULT_LANG, apply_direction, t  # noqa: E402

st.set_page_config(page_title="KPMG GenAI Assessment", page_icon="🩺", layout="wide")

with st.sidebar:
    choice = st.radio(
        "Language / שפה",
        ["English", "עברית"],
        horizontal=True,
        index=1 if st.session_state.get("ui_lang", DEFAULT_LANG) == "he" else 0,
        key="lang_radio",
    )
    st.session_state["ui_lang"] = "he" if choice == "עברית" else "en"

apply_direction()
pages = [
    st.Page(ROOT / "frontend/views/overview.py", title=t("nav_overview"), icon="🏠", default=True),
    st.Page(ROOT / "frontend/views/extraction.py", title=t("nav_extract"), icon="📄", url_path="extraction"),
    st.Page(ROOT / "frontend/views/chat.py", title=t("nav_chat"), icon="💬", url_path="chat"),
    st.Page(
        ROOT / "frontend/views/observability.py", title=t("nav_obs"), icon="📈", url_path="observability"
    ),
    st.Page(ROOT / "frontend/views/evaluation.py", title=t("nav_eval"), icon="🧪", url_path="evaluation"),
]
st.navigation(pages).run()
