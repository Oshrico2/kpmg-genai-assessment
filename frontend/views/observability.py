"""Sanitized local metrics from the three services. No user content exists in these records by construction."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from frontend.ui import CHAT_INTERNAL_URL, EXTRACTION_URL, GATEWAY_TOKEN, GATEWAY_URL, get_json, tr

st.title(tr("AI observability", "ניטור AI"))
st.caption(
    tr(
        "Aggregated from bounded, allowlisted metric records (no messages, profile values, OCR text or prompts). "
        "Mock-mode records are labeled; unknown costs are shown as unknown, never as zero.",
        "מצטבר מרשומות מדדים מוגבלות ומסוננות (ללא הודעות, ערכי פרופיל, טקסט OCR או פרומפטים). רשומות mock מסומנות; "
        "עלות לא ידועה מוצגת כלא ידועה ולא כאפס.",
    )
)
gw_headers = {"X-Internal-Token": GATEWAY_TOKEN} if GATEWAY_TOKEN else None
sources = {
    "ai_gateway": get_json(f"{GATEWAY_URL}/internal/metrics/summary", headers=gw_headers),
    "chat": get_json(f"{CHAT_INTERNAL_URL}/v1/metrics/summary"),
    "extraction": get_json(f"{EXTRACTION_URL}/v1/metrics/summary"),
}
if not any(sources.values()):
    st.error(tr("No service reachable — no data.", "אין שירות זמין — אין נתונים."))
    st.stop()

gw = (sources["ai_gateway"] or {}).get("summary") or {}
calls = gw.get("provider_calls", {})
modes = gw.get("modes", {})
st.markdown(
    tr("**Data mode:** ", "**מצב הנתונים:** ")
    + (", ".join(f"{k}: {v}" for k, v in modes.items()) or "no data")
)
if modes and set(modes) == {"mock"}:
    st.warning(
        tr(
            "All records so far come from MOCK mode — latencies and tokens are synthetic, not Azure measurements.",
            "כל הרשומות עד כה ממצב MOCK — זמני תגובה וטוקנים סינתטיים, לא מדידות Azure.",
        )
    )


def bar_table(counts: dict, label: str) -> None:
    total = max(counts.values()) if counts else 1
    st.dataframe(
        pd.DataFrame([{label: k, "calls": v} for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]),
        hide_index=True,
        use_container_width=True,
        column_config={
            "calls": st.column_config.ProgressColumn("calls", min_value=0, max_value=total, format="%d")
        },
    )


def show(v):
    return "—" if v is None else v  # 0 is a real value, only None means "no data"


def ms(v):
    return "—" if v is None else f"{v:,.0f}"


k = st.columns(4)
k[0].metric(tr("Provider calls", "קריאות למודל"), calls.get("count", 0))
k[1].metric("p50 ms", ms(calls.get("p50_ms")))
k[2].metric("p95 ms", ms(calls.get("p95_ms")))
k[3].metric(tr("Escalations", "הסלמות"), calls.get("escalations", 0))
k2 = st.columns(4)
k2[0].metric(tr("Input tokens", "טוקנים נכנסים"), show(calls.get("input_tokens")))
k2[1].metric(tr("Output tokens", "טוקנים יוצאים"), show(calls.get("output_tokens")))
cost = calls.get("estimated_cost_usd")
k2[2].metric(
    tr("Est. cost (USD)", "עלות משוערת ($)"),
    f"{cost:.6f}" if cost is not None else tr("unknown", "לא ידוע"),
    help=tr(
        f"{calls.get('calls_with_unknown_cost', 0)} calls without verified unit prices",
        f"{calls.get('calls_with_unknown_cost', 0)} קריאות ללא מחירון מאומת",
    ),
)
k2[3].metric(
    tr("Live records", "רשומות חיות"),
    modes.get("live", 0),
    help=tr(f"mock records: {modes.get('mock', 0)}", f"רשומות mock: {modes.get('mock', 0)}"),
)

c1, c2 = st.columns(2)
with c1:
    st.subheader(tr("Model distribution", "התפלגות מודלים"))
    if calls.get("by_model"):
        bar_table(calls["by_model"], "model")
    else:
        st.caption(tr("no data", "אין נתונים"))
    st.subheader(tr("Route reasons", "סיבות ניתוב"))
    st.dataframe(
        pd.DataFrame(list(calls.get("route_reasons", {}).items()), columns=["reason", "calls"]),
        hide_index=True,
        use_container_width=True,
    )
with c2:
    st.subheader(tr("Calls by purpose", "קריאות לפי מטרה"))
    if calls.get("by_purpose"):
        bar_table(calls["by_purpose"], "purpose")
    else:
        st.caption(tr("no data", "אין נתונים"))
    st.subheader(tr("Errors & privacy blocks", "שגיאות וחסימות פרטיות"))
    rows = []
    for name, src in sources.items():
        summ = (src or {}).get("summary") or {}
        rows.append(
            {
                "service": name,
                "requests": summ.get("requests", {}).get("count"),
                "p95_ms": summ.get("requests", {}).get("p95_ms"),
                "errors": sum((summ.get("errors") or {}).values()),
                "privacy_blocks": summ.get("privacy_blocks"),
                "record_modes": ", ".join(f"{m}:{n}" for m, n in (summ.get("modes") or {}).items()) or "—",
            }
        )
    st.dataframe(rows, hide_index=True, use_container_width=True)

chat = (sources["chat"] or {}).get("summary") or {}
ext = (sources["extraction"] or {}).get("summary") or {}
st.subheader(tr("Chat tools & retrieval", "כלי צ׳אט ושליפה"))
t1, t2 = st.columns(2)
with t1:
    st.dataframe(
        pd.DataFrame(list(chat.get("tools", {}).items()), columns=["tool:result", "count"]),
        hide_index=True,
        use_container_width=True,
    )
with t2:
    rag = chat.get("rag", {})
    st.metric(tr("RAG queries", "שאילתות RAG"), rag.get("queries", 0))
    st.metric(
        tr("Mean results / top similarity", "תוצאות ממוצע / דמיון עליון"),
        f"{rag.get('mean_results') or '—'} / {rag.get('mean_top_score') or '—'}",
        help=tr(
            "Cosine similarity is a ranking signal, not a probability.",
            "דמיון קוסינוס הוא סימן דירוג, לא הסתברות.",
        ),
    )
st.metric(tr("OCR warnings (extraction)", "אזהרות OCR (חילוץ)"), ext.get("ocr_warnings", 0))
if sources["ai_gateway"] and sources["ai_gateway"].get("ledger"):
    st.subheader(tr("Live budget ledger", "יומן תקציב חי"))
    st.json(sources["ai_gateway"]["ledger"])
