"""Healthcare chat page. The conversation lives in the embedded browser component's JS memory only."""

from __future__ import annotations

import streamlit as st

from frontend.components.chat_component import chat_browser
from frontend.ui import CHAT_PUBLIC_URL, lang, mode_banner, tr

st.title(tr("Healthcare services chat", "צ׳אט שירותי בריאות"))
mode_banner()
st.caption(
    tr(
        "Tell the assistant about yourself in free text (Hebrew or English). It collects your details, shows a read-only "
        "summary for confirmation, then answers questions from the supplied HMO knowledge base for your HMO and tier. "
        "Sample data only — not medical advice and not an identity check.",
        "ספרו לעוזר על עצמכם בטקסט חופשי (עברית או אנגלית). הוא יאסוף את הפרטים, יציג סיכום לקריאה בלבד לאישור, ואז יענה "
        "על שאלות מתוך בסיס הידע של הקופות בהתאם לקופה ולמסלול שלכם. נתוני דוגמה בלבד — לא ייעוץ רפואי ולא אימות זהות.",
    )
)
chat_browser(chat_url=CHAT_PUBLIC_URL, locale=lang())
st.caption(
    tr(
        "Privacy: names and identifiers are masked locally before any text reaches the language model; the review "
        "summary is rendered in your browser from local memory.",
        "פרטיות: שמות ומזהים מוסתרים מקומית לפני שטקסט כלשהו מגיע למודל השפה; סיכום הפרטים מוצג בדפדפן מתוך הזיכרון המקומי.",
    )
)
