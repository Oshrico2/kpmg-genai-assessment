"""Turn a normalized OCR layout into a privacy-safe document for the LLM.

* Words are grouped into segments (same line, small horizontal gaps) and ordered RTL with LTR runs (bidi-lite).
* Printed form labels stay visible; every other token (names, digits, free text) becomes an opaque reference minted
  in this request's RefMap with provenance (page/segment) and OCR confidence.
* Runs of single-digit boxes are merged (8 digits -> DD / MM / YYYY refs; otherwise one ref).
* Selection marks get their adjacent printed label attached deterministically (checkbox is right of its label).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from services.extraction.app.ocr.layout import Box, Layout, SelectionMark, Word
from shared.forms.form283 import DOC_PREFIX, is_label_word, is_template_token
from shared.privacy.refs import TOKEN_RE, RefKind, RefMap

SEGMENT_GAP = 22.0  # ~2% of page width (digit boxes are ~18 apart; label/value gaps are larger)
TOKEN_SPLIT = re.compile(r"(\d+|[^\d\W]+(?:['׳\"״][^\d\W]+)*|\S)", re.UNICODE)


@dataclass
class Segment:
    id: str
    page: int
    box: Box
    text: str
    kind: str  # label | value | mixed
    refs: list[str] = field(default_factory=list)
    near: dict[str, str] = field(
        default_factory=dict
    )  # printed labels geometrically adjacent (above/right/below)


@dataclass
class SafeDocument:
    segments: list[Segment]
    checkboxes: list[dict]
    pages_included: list[int]
    ref_confidence: dict[str, float | None]

    def segment_words(self) -> dict[str, set[str]]:
        """ref -> visible printed words of the same segment (evidence for literal words inside a value)."""
        out: dict[str, set[str]] = {}
        for seg in self.segments:
            visible = set(re.findall(r"[^\s/.:\-,()'\"׳״]+", TOKEN_RE.sub(" ", seg.text)))
            for tok in seg.refs:
                out[tok] = visible
        return out

    def to_message(self) -> str:
        pages: dict[int, dict] = {}
        for s in self.segments:
            pages.setdefault(s.page, {"page": s.page, "segments": [], "checkboxes": []})["segments"].append(
                {
                    "id": s.id,
                    "box": [round(s.box.x0), round(s.box.y0), round(s.box.x1), round(s.box.y1)],
                    "kind": s.kind,
                    "text": s.text,
                    **({"near_labels": s.near} if s.near else {}),
                }
            )
        for cb in self.checkboxes:
            pages.setdefault(cb["page"], {"page": cb["page"], "segments": [], "checkboxes": []})[
                "checkboxes"
            ].append({k: v for k, v in cb.items() if k != "page"})
        return DOC_PREFIX + json.dumps(
            {"pages": [pages[k] for k in sorted(pages)]}, ensure_ascii=False, separators=(",", ":")
        )


def _is_hebrew(s: str) -> bool:
    return any("֐" <= c <= "׿" for c in s)


def _order(words: list[Word]) -> list[Word]:
    """RTL order overall; consecutive non-Hebrew tokens keep their LTR order (digits, Latin)."""
    rtl = sorted(words, key=lambda w: -w.box.x0)
    out: list[Word] = []
    run: list[Word] = []
    for w in rtl:
        if _is_hebrew(w.text):
            out.extend(reversed(run))
            run = []
            out.append(w)
        else:
            run.append(w)
    out.extend(reversed(run))
    return out


def _split_segments(words: list[Word]) -> list[list[Word]]:
    ws = sorted(words, key=lambda w: w.box.x0)
    groups: list[list[Word]] = []
    for w in ws:
        if groups and w.box.x0 - groups[-1][-1].box.x1 <= SEGMENT_GAP:
            groups[-1].append(w)
        else:
            groups.append([w])
    return groups


def _min_conf(ws: list[Word]) -> float | None:
    vals = [w.confidence for w in ws if w.confidence is not None]
    return min(vals) if vals else None


def _mask_segment(
    words: list[Word], page: int, refmap: RefMap, prov: str, conf: dict[str, float | None]
) -> tuple[str, str, list[str]]:
    ordered = _order(words)
    refs: list[str] = []
    texts: list[str] = []
    n_label = n_value = 0

    def mint(value: str, kind: RefKind, c: float | None) -> str:
        tok = refmap.add(value, kind, prov, c, dedupe=False)
        conf[tok] = c
        refs.append(tok)
        return tok

    i = 0
    while i < len(ordered):
        w = ordered[i]
        if is_label_word(w.text) or is_template_token(page, w.text, w.box.cx, w.box.cy):
            texts.append(w.text)
            n_label += 1
            i += 1
            continue
        # A run of single-digit boxes -> one identifier, or DD / MM / YYYY when exactly 8 digits.
        j = i
        while (
            j < len(ordered)
            and re.fullmatch(r"\d+", ordered[j].text)
            and not is_template_token(page, ordered[j].text, ordered[j].box.cx, ordered[j].box.cy)
        ):
            j += 1
        if j - i >= 2:
            run = ordered[i:j]
            digits = "".join(x.text for x in run)
            c = _min_conf(run)
            if len(digits) == 8:
                texts.append(
                    " / ".join(mint(p, RefKind.DIGITS, c) for p in (digits[:2], digits[2:4], digits[4:]))
                )
            else:
                texts.append(mint(digits, RefKind.DIGITS, c))
            n_value += 1
            i = j
            continue
        # OCR engines often return a whole digit-box date as one 8-digit word ("25012023"): split it into
        # DD / MM / YYYY references so the model can map the parts (it can still join them for other fields).
        if re.fullmatch(r"\d{8}", w.text):
            texts.append(
                " / ".join(
                    mint(p, RefKind.DIGITS, w.confidence) for p in (w.text[:2], w.text[2:4], w.text[4:])
                )
            )
            n_value += 1
            i += 1
            continue
        pieces = []
        for m in TOKEN_SPLIT.finditer(w.text):
            piece = m.group(0)
            if re.fullmatch(r"\d+", piece):
                pieces.append(mint(piece, RefKind.DIGITS, w.confidence))
            elif re.fullmatch(r"[^\d\W]+(?:['׳\"״][^\d\W]+)*", piece):
                pieces.append(mint(piece, RefKind.WORD, w.confidence))
            else:
                pieces.append(piece)  # punctuation / separators stay visible
        texts.append("".join(pieces))
        n_value += 1
        i += 1
    kind = "label" if n_value == 0 else ("value" if n_label == 0 else "mixed")
    return " ".join(texts), kind, refs


def _attach_checkbox_labels(page_no: int, marks: list[SelectionMark], words: list[Word]) -> list[dict]:
    out = []
    for i, m in enumerate(sorted(marks, key=lambda m: (round(m.box.cy / 12), -m.box.x0))):
        row = [w for w in words if abs(w.box.cy - m.box.cy) <= 12 and w.box.x1 <= m.box.x0 + 3]
        other_marks_left = [
            o.box.x1 for o in marks if o is not m and abs(o.box.cy - m.box.cy) <= 12 and o.box.x1 <= m.box.x0
        ]
        stop = max(other_marks_left) if other_marks_left else m.box.x0 - 260
        label_words = [w for w in row if w.box.x0 >= stop - 2 and is_label_word(w.text)]
        label = " ".join(w.text for w in _order(label_words)) if label_words else ""
        out.append(
            {
                "id": f"c{page_no}_{i + 1}",
                "page": page_no,
                "selected": m.selected,
                "label": label,
                "box": [round(m.box.x0), round(m.box.y0), round(m.box.x1), round(m.box.y1)],
                "confidence": m.confidence,
            }
        )
    return out


def _overlap(a: Box, b: Box) -> float:
    return min(a.x1, b.x1) - max(a.x0, b.x0)


def _attach_near_labels(segs: list[Segment]) -> None:
    """For each value/mixed segment, the nearest printed label above (column header), to the right on the same row
    (RTL row label) and directly below. Pure geometry; label text is template text.

    "above": prefer the label with the largest relative horizontal overlap (centered boxes, e.g. date boxes); RTL
    text fields start under their label's right edge and extend LEFT, so right-edge proximity is the fallback."""
    labels = [s for s in segs if s.kind == "label" and not re.fullmatch(r"[\d\W_]*", s.text)]
    for s in segs:
        if s.kind == "label":
            continue
        near: dict[str, str] = {}
        # candidates: labels just above that either overlap the value horizontally (centered boxes such as the
        # date boxes) or whose right edge the value starts under (RTL text fields extending left)
        above = [
            lb
            for lb in labels
            if lb.box.y1 <= s.box.y0 + 4
            and s.box.y0 - lb.box.y1 <= 45
            and (_overlap(lb.box, s.box) > 0 or lb.box.x0 - 200 <= s.box.x1 <= lb.box.x1 + 15)
        ]
        if above:
            near["above"] = min(
                above,
                key=lambda lb: (
                    round((s.box.y0 - lb.box.y1) / 16),  # same printed row -> tie, overlap decides
                    -max(0.0, _overlap(lb.box, s.box))
                    / max(1.0, min(lb.box.x1 - lb.box.x0, s.box.x1 - s.box.x0)),
                    abs(lb.box.x1 - s.box.x1),
                ),
            ).text
        right = [
            lb
            for lb in labels
            if abs(lb.box.cy - s.box.cy) <= 14 and lb.box.x0 >= s.box.x1 - 5 and lb.box.x0 - s.box.x1 <= 450
        ]
        if right:
            near["right"] = min(right, key=lambda lb: lb.box.x0 - s.box.x1).text
        below = [
            lb
            for lb in labels
            if lb.box.y0 >= s.box.y1 - 4 and lb.box.y0 - s.box.y1 <= 30 and _overlap(lb.box, s.box) > -8
        ]
        if below:
            near["below"] = min(below, key=lambda lb: lb.box.y0 - s.box.y1).text
        s.near = near


def build_safe_document(layout: Layout, refmap: RefMap) -> SafeDocument:
    segments: list[Segment] = []
    checkboxes: list[dict] = []
    conf: dict[str, float | None] = {}
    included: list[int] = []
    for page in layout.pages:
        page_segments: list[Segment] = []
        all_words: list[Word] = []
        for line in sorted(page.lines, key=lambda ln: (ln.box.cy, -ln.box.x0)):
            all_words.extend(line.words)
            for group in _split_segments(line.words):
                sid = f"p{page.number}s{len(page_segments) + 1}"
                text, kind, refs = _mask_segment(group, page.number, refmap, f"ocr:{sid}", conf)
                box = Box(
                    min(w.box.x0 for w in group),
                    min(w.box.y0 for w in group),
                    max(w.box.x1 for w in group),
                    max(w.box.y1 for w in group),
                )
                page_segments.append(Segment(sid, page.number, box, text, kind, refs))
        _attach_near_labels(page_segments)
        page_boxes = _attach_checkbox_labels(page.number, page.marks, all_words)
        has_values = any(s.kind != "label" for s in page_segments) or any(c["selected"] for c in page_boxes)
        if has_values or page.number == 1:
            segments.extend(page_segments)
            checkboxes.extend(page_boxes)
            included.append(page.number)
    return SafeDocument(
        segments=segments, checkboxes=checkboxes, pages_included=included, ref_confidence=conf
    )
