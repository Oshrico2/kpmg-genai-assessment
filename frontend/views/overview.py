from __future__ import annotations

import streamlit as st

from frontend.ui import mode_banner, service_status, tr

st.title(tr("KPMG GenAI Developer Assessment", "מטלת GenAI Developer — KPMG"))
status = service_status()
mode_banner(status)

c1, c2 = st.columns(2)
with c1:
    st.subheader(tr("Part 1 · Form 283 extraction", "חלק 1 · חילוץ טופס 283"))
    st.markdown(
        tr(
            "Upload a National Insurance form 283 (PDF/JPG). **Azure Document Intelligence** reads the layout; values "
            "are replaced by opaque references before **Azure OpenAI** maps them to the exact 35-field JSON; references are "
            "restored locally and every value is checked against OCR evidence.",
            "העלו טופס 283 של ביטוח לאומי (PDF/JPG). **Azure Document Intelligence** קורא את המבנה; הערכים מוחלפים "
            "במזהים אטומים לפני ש-**Azure OpenAI** ממפה אותם ל-JSON המדויק בן 35 השדות; המזהים משוחזרים מקומית וכל ערך "
            "נבדק מול ראיות ה-OCR.",
        )
    )
with c2:
    st.subheader(tr("Part 2 · Stateless HMO chatbot", "חלק 2 · צ׳אט קופות חולים ללא מצב"))
    st.markdown(
        tr(
            "The LLM collects your profile with native tool calls (validated in code), shows a read-only review for "
            "explicit confirmation, then answers from the six supplied HTML files filtered to your HMO and tier. "
            "All conversation state stays in your browser tab.",
            "ה-LLM אוסף את הפרופיל באמצעות קריאות כלים (עם אימות בקוד), מציג סיכום לאישור מפורש, ואז עונה מתוך ששת קובצי "
            "ה-HTML שסופקו, מסוננים לפי הקופה והמסלול שלכם. כל מצב השיחה נשמר בלשונית הדפדפן בלבד.",
        )
    )

st.subheader(tr("Architecture", "ארכיטקטורה"))
st.graphviz_chart("""
digraph G { rankdir=TB; nodesep=0.5; node [shape=box, style="rounded,filled", fillcolor="#eef3ff", color="#00338d", fontname="Arial", fontsize=16]; edge [fontsize=12];
 UI [label="Streamlit UI :8501"]; B [label="Browser chat memory (JS)"]; EX [label="Extraction :8001"];
 CH [label="Chat (stateless) :8002"]; GW [label="AI Gateway :8003 (internal)"]; DI [label="Azure Document Intelligence"];
 AO [label="Azure OpenAI: GPT-4o mini / GPT-4o / ADA-002"]; KB [label="Local KB index (NumPy)"];
 UI -> EX [label="upload"]; UI -> B; B -> CH [label="state + message"]; EX -> DI [label="original file"];
 EX -> GW [label="masked layout"]; CH -> GW [label="masked prompts/tools"]; CH -> KB; GW -> AO [label="native SDK"]; }
""")

st.subheader(tr("Service health", "בריאות השירותים"))
cols = st.columns(3)
for col, (name, data) in zip(cols, status.items(), strict=True):
    with col:
        ok = data is not None
        st.metric(name, tr("ready" if ok else "unreachable", "זמין" if ok else "לא זמין"))
        if data:
            st.json(data, expanded=False)
st.caption(
    tr(
        "Health checks are configuration-only and never call Azure.",
        "בדיקות הבריאות בודקות תצורה בלבד ואינן קוראות ל-Azure.",
    )
)
