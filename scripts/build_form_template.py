"""Derive the label vocabulary of the blank form 283 from the local 283_raw.pdf text layer.

Writes shared/forms/form283_labels.json: the set of printed label words only (no filled values). Used to decide
which OCR tokens are form template text (shown to the LLM) versus filled-in values (masked as references).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.extraction.app.ocr.text_layer import pdf_text_layout, replay_layout_from_json  # noqa: E402

src = ROOT / "phase1_data" / "283_raw.pdf"
layout = pdf_text_layout(src.read_bytes())
words = set()
for page in layout.pages:
    for line in page.lines:
        for w in line.words:
            t = w.text.strip(".,:;()\"'")
            if t and not t.isdigit():
                words.add(t)
# Optional: union with a cached Azure DI read of the SAME blank form (evals/private/ocr_cache, produced only by an
# approved live eval). DI tokenizes some printed words differently from the PDF text layer.
_cache = ROOT / "evals" / "private" / "ocr_cache" / f"{hashlib.sha256(src.read_bytes()).hexdigest()}.json"
if _cache.exists():
    _di = replay_layout_from_json(json.loads(_cache.read_text(encoding="utf-8")))
    for _page in _di.pages:
        for _line in _page.lines:
            for _w in _line.words:
                _t = _w.text.strip(".,:;()\"'")
                if _t and not any(c.isdigit() for c in _t):
                    words.add(_t)
    print("included cached DI read of the blank form")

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
