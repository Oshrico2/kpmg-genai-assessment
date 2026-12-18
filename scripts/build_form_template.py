"""Derive the label vocabulary of the blank form 283 from the local 283_raw.pdf text layer.

Writes shared/forms/form283_labels.json: the set of printed label words only (no filled values). Used to decide
which OCR tokens are form template text (shown to the LLM) versus filled-in values (masked as references).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.extraction.app.ocr.text_layer import pdf_text_layout  # noqa: E402

src = ROOT / "phase1_data" / "283_raw.pdf"
layout = pdf_text_layout(src.read_bytes())
words = set()
for page in layout.pages:
    for line in page.lines:
        for w in line.words:
            t = w.text.strip(".,:;()\"'")
            if t and not t.isdigit():
                words.add(t)
# Printed digits/symbols with their positions (section numbers, pre-printed phone prefixes, page numbers ...).
positioned = [
    {"page": page.number, "text": w.text, "x": round(w.box.cx, 1), "y": round(w.box.cy, 1)}
    for page in layout.pages
    for line in page.lines
    for w in line.words
    if any(c.isdigit() for c in w.text)
]
out = ROOT / "shared" / "forms" / "form283_labels.json"
out.write_text(
    json.dumps({"words": sorted(words), "positioned_tokens": positioned}, ensure_ascii=False, indent=0),
    encoding="utf-8",
)
print(f"{len(words)} label words, {len(positioned)} positioned template tokens -> {out}")
