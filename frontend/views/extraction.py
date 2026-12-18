"""Part 1 UI: upload PDF/JPG, show the exact JSON and (separately) the validation report."""

from __future__ import annotations

import json

import httpx
import streamlit as st

from frontend.ui import EXTRACTION_URL, lang, mode_banner, tr

st.title(tr("Form 283 field extraction", "חילוץ שדות מטופס 283"))
mode = mode_banner()
st.info(
    tr(
        "Privacy: the original file is sent to Azure Document Intelligence for OCR (required by the assignment). "
        "Before any text reaches the language model, every filled-in value is replaced by an opaque reference; values "
        "are restored locally. Use only synthetic or authorized documents. Files are not stored.",
        "פרטיות: הקובץ המקורי נשלח ל-Azure Document Intelligence לצורך OCR (כנדרש במטלה). לפני שטקסט כלשהו מגיע למודל "
        "השפה, כל ערך שמולא מוחלף במזהה אטום; הערכים משוחזרים מקומית. השתמשו רק במסמכים סינתטיים או מורשים. הקבצים "
        "אינם נשמרים.",
    )
)

upload = st.file_uploader(
    tr("Upload a PDF or JPG (max 10 MB)", "העלו PDF או JPG (עד 10MB)"),
    type=["pdf", "jpg", "jpeg"],
    accept_multiple_files=False,
)
if upload is not None and st.button(tr("Extract fields", "חילוץ שדות"), type="primary"):
    with st.spinner(tr("Running OCR and extraction…", "מריץ OCR וחילוץ…")):
        try:
            r = httpx.post(
                f"{EXTRACTION_URL}/v1/extract",
                timeout=180,
                files={"file": (upload.name, upload.getvalue(), upload.type or "application/octet-stream")},
            )
            body = r.json()
        except (httpx.HTTPError, ValueError):
            r, body = None, None
    if r is None or body is None:
        st.error(tr("The extraction service is unreachable.", "שירות החילוץ אינו זמין."))
    elif r.status_code != 200:
        err = body.get("error", {})
        st.error(err.get("message_he") if lang() == "he" else err.get("message", "Error"))
        st.caption(f"code: {err.get('code')} · request: {err.get('requestId')}")
    else:
        # Kept only for this render; it is the user's own document result.
        st.session_state["last_extraction"] = body

result = st.session_state.get("last_extraction")
if result:
    data, report = result["data"], result["validation"]
    left, right = st.columns([3, 2])
    with left:
        st.subheader(tr("Extracted JSON (exact required format)", "JSON שחולץ (בפורמט הנדרש בדיוק)"))
        pretty = json.dumps(data, ensure_ascii=False, indent=2)
        st.code(pretty, language="json")
        st.download_button(
            tr("Download JSON", "הורדת JSON"),
            pretty.encode("utf-8"),
            file_name="form283.json",
            mime="application/json",
        )
        if result.get("mode") == "mock":
            st.warning(
                tr(
                    "Mock mode: OCR read the PDF text layer and fields were mapped by a heuristic, "
                    "not by Azure OpenAI.",
                    "מצב Mock: ה-OCR קרא את שכבת הטקסט של ה-PDF והשדות מופו בהיוריסטיקה, לא ב-Azure OpenAI.",
                )
            )
    with right:
        st.subheader(tr("Validation report", "דוח אימות"))
        c1, c2, c3 = st.columns(3)
        c1.metric(tr("Filled", "מולאו"), f"{report['filled_fields']}/{report['total_fields']}")
        c2.metric(tr("Warnings", "אזהרות"), report["fields_with_warnings"])
        c3.metric(tr("Rejected", "נדחו"), report["rejected_values"])
        st.caption(report["note"])
        rows = [
            {
                "field": f["path"],
                "status": f["status"],
                "warnings": ", ".join(f["warnings"]),
                "ocr_conf": f["min_ocr_confidence"],
            }
            for f in report["fields"]
        ]
        st.dataframe(rows, hide_index=True, use_container_width=True, height=420)
        with st.expander(tr("OCR & model route", "OCR ומסלול מודל")):
            st.json(
                {"ocr": report["ocr"], "model_route": report["model_route"], "warnings": report["warnings"]}
            )
