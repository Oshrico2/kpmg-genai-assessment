"""OFFLINE mock OCR: reads a PDF's embedded text layer (no network). Clearly labeled ``mock:pdf-text-layer``.

The supplied PDFs store Hebrew in visual order, so Hebrew words are reversed back to logical order. Check marks are
vector curves drawn over Wingdings checkbox glyphs; a box counts as selected when such a curve overlaps it. Images
(JPG) have no text layer: they are served from recorded replay fixtures when available, otherwise empty + warning.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pdfplumber

from services.extraction.app.ocr.layout import Box, Layout, Line, Page, SelectionMark, Word

CHECKBOX_GLYPHS = {"", "", "☐", ""}
REPLAY_DIR = Path(__file__).resolve().parents[4] / "evals" / "fixtures" / "ocr_replay"


def _is_hebrew(s: str) -> bool:
    return any("֐" <= c <= "׿" for c in s)


def _undouble(word: str) -> str:
    """Bold text in these PDFs is over-printed, yielding doubled letters ("בבקקששהה" -> "בקשה")."""
    if len(word) >= 4 and len(word) % 2 == 0 and all(word[i] == word[i + 1] for i in range(0, len(word), 2)):
        return word[::2]
    return word


def _logical(word: str) -> str:
    word = _undouble(word.replace("_", ""))
    return word[::-1] if _is_hebrew(word) else word


def pdf_text_layout(data: bytes) -> Layout:
    pages: list[Page] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for pno, pg in enumerate(pdf.pages, start=1):
            W, H = float(pg.width), float(pg.height)

            def nb(o, W=W, H=H) -> Box:
                return Box(
                    o["x0"] / W * 1000, o["top"] / H * 1000, o["x1"] / W * 1000, o["bottom"] / H * 1000
                )

            ticks = [
                nb(c)
                for c in pg.curves
                if 4 <= (c["x1"] - c["x0"]) <= 16 and 3 <= (c["bottom"] - c["top"]) <= 10
            ]
            marks = []
            for ch in pg.chars:
                if ch["text"] in CHECKBOX_GLYPHS:
                    b = nb(ch)
                    sel = any(
                        t.x0 < b.x1 + 4 and t.x1 > b.x0 - 4 and t.y0 < b.y1 + 4 and t.y1 > b.y0 - 4
                        for t in ticks
                    )
                    marks.append(SelectionMark(selected=sel, box=b, confidence=None))
            words = pg.extract_words(
                keep_blank_chars=False, use_text_flow=False, x_tolerance=1.5, y_tolerance=2
            )
            rows: dict[int, list[Word]] = {}
            for w in words:
                text = "".join(c for c in w["text"] if c not in CHECKBOX_GLYPHS and not ("" <= c <= ""))
                text = text.strip("_").strip()
                if not text:
                    continue
                word = Word(text=_logical(text), box=nb(w), confidence=None)
                key = round(word.box.cy / 6)
                rows.setdefault(key, []).append(word)
            lines = [Line(words=sorted(ws, key=lambda x: -x.box.x0)) for _, ws in sorted(rows.items())]
            pages.append(Page(number=pno, lines=lines, marks=marks))
    return Layout(pages=pages, source="mock:pdf-text-layer")


def replay_layout(data: bytes) -> Layout | None:
    path = REPLAY_DIR / f"{hashlib.sha256(data).hexdigest()}.json"
    if not path.exists():
        return None
    layout = replay_layout_from_json(json.loads(path.read_text(encoding="utf-8")))
    layout.source = "mock:replay"
    return layout


def replay_layout_from_json(raw: dict) -> Layout:
    pages = []
    for p in raw["pages"]:
        lines = [
            Line(words=[Word(w["text"], Box(*w["box"]), w.get("confidence")) for w in ln])
            for ln in p["lines"]
        ]
        marks = [SelectionMark(m["selected"], Box(*m["box"]), m.get("confidence")) for m in p["marks"]]
        pages.append(Page(number=p["number"], lines=lines, marks=marks))
    return Layout(pages=pages, source=raw.get("source", "replay"))


def layout_to_json(layout: Layout) -> dict:
    return {
        "source": layout.source,
        "pages": [
            {
                "number": p.number,
                "lines": [
                    [
                        {
                            "text": w.text,
                            "box": [w.box.x0, w.box.y0, w.box.x1, w.box.y1],
                            "confidence": w.confidence,
                        }
                        for w in ln.words
                    ]
                    for ln in p.lines
                ],
                "marks": [
                    {
                        "selected": m.selected,
                        "box": [m.box.x0, m.box.y0, m.box.x1, m.box.y1],
                        "confidence": m.confidence,
                    }
                    for m in p.marks
                ],
            }
            for p in layout.pages
        ],
    }


class MockOCR:
    async def analyze(self, data: bytes, kind: str) -> Layout:
        replay = replay_layout(data)
        if replay is not None:
            return replay
        if kind == "pdf":
            return pdf_text_layout(data)
        return Layout(
            pages=[Page(number=1)],
            source="mock:no-text-layer",
            warnings=["mock_ocr_cannot_read_images: enable live Azure Document Intelligence for JPG"],
        )

    async def aclose(self) -> None:
        return None
