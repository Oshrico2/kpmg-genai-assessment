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
from shared.forms.form283 import CHECKBOX_FIELDS, DOC_PREFIX, is_label_word, is_template_token
from shared.privacy.refs import TOKEN_RE, RefKind, RefMap

_OPTION_LABELS = frozenset().union(*CHECKBOX_FIELDS.values())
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
    # printed label words inside a "mixed" segment ("09:45 כאשר עבדתי ב" -> "כאשר עבדתי ב") and their box
    label_text: str = ""
    label_box: Box | None = None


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


def _bbox(ws: list[Word]) -> Box:
    return Box(
        min(w.box.x0 for w in ws),
        min(w.box.y0 for w in ws),
        max(w.box.x1 for w in ws),
        max(w.box.y1 for w in ws),
    )


def _is_printed(w: Word, page: int) -> bool:
    return is_label_word(w.text) or is_template_token(page, w.text, w.box.cx, w.box.cy)


def _merge_value_runs(groups: list[list[Word]], page: int) -> list[list[Word]]:
    """Join filled-in word groups that sit next to each other on the same text row but were returned as separate
    OCR lines (typical for digitally filled PDFs, where every word is its own line). Without this each word is a
    segment of its own and a left-to-right value inside the right-to-left form ("Hanamal 12 Haifa") loses its reading
    order. Only groups without any printed label word are joined, with the same gap limit as inside one OCR line, so
    labels keep their own segments; neighbouring form cells stay apart because groups under different column
    headers (first name | ID number, city | postal code) are never joined."""
    headers = [
        Segment("", page, _bbox(g), " ".join(w.text for w in g), "label")
        for g in groups
        if all(_is_printed(w, page) for w in g) and _is_label_evidence(" ".join(w.text for w in g))
    ]
    out: list[list[Word]] = []
    for group in groups:
        box = _bbox(group)
        target = None
        if not any(_is_printed(w, page) for w in group):
            for prev in out:
                pb = _bbox(prev)
                same_row = abs(pb.cy - box.cy) <= 4 and min(pb.y1, box.y1) - max(pb.y0, box.y0) > 0
                gap = max(box.x0 - pb.x1, pb.x0 - box.x1)
                if (
                    same_row
                    and -2 <= gap <= SEGMENT_GAP
                    and not any(_is_printed(w, page) for w in prev)
                    and _label_above(box, headers) == _label_above(pb, headers)
                ):
                    target = prev
                    break
        if target is not None:
            target.extend(group)
        else:
            out.append(list(group))
    return out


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


def _label_above(box: Box, labels: list[Segment]) -> str | None:
    """The printed label geometrically closest above ``box`` (usually its column header)."""
    # candidates: labels just above that either overlap the value horizontally (centered boxes such as the
    # date boxes) or whose right edge the value starts under (RTL text fields extending left)
    above = [
        lb
        for lb in labels
        if lb.box.y1 <= box.y0 + 4
        and box.y0 - lb.box.y1 <= 45
        and (_overlap(lb.box, box) > 0 or lb.box.x0 - 200 <= box.x1 <= lb.box.x1 + 15)
    ]
    if not above:
        return None
    return min(
        above,
        key=lambda lb: (
            round((box.y0 - lb.box.y1) / 16),  # same printed row -> tie, overlap decides
            -max(0.0, _overlap(lb.box, box)) / max(1.0, min(lb.box.x1 - lb.box.x0, box.x1 - box.x0)),
            abs(lb.box.x1 - box.x1),
        ),
    ).text


def _is_label_evidence(text: str) -> bool:
    """Single stray characters (OCR noise such as a lone "ח") identify nothing and are not label evidence."""
    return len(re.findall(r"[^\W\d_]", text)) >= 2


def _attach_near_labels(segs: list[Segment]) -> None:
    """For each value/mixed segment, the nearest printed label above (column header), to the right on the same row
    (RTL row label) and directly below. Pure geometry; label text is template text.

    "above": prefer the label with the largest relative horizontal overlap (centered boxes, e.g. date boxes); RTL
    text fields start under their label's right edge and extend LEFT, so right-edge proximity is the fallback."""
    labels = [s for s in segs if s.kind == "label" and _is_label_evidence(s.text)]
    # Row labels printed inside a mixed segment: OCR may read "<time> כאשר עבדתי ב" as one run, which hides the label
    # of the value to its left. Their printed part counts as a row label ("right") for OTHER segments.
    inline = [
        Segment(m.id, m.page, m.label_box, m.label_text, "label")
        for m in segs
        if m.kind == "mixed" and m.label_box is not None and len(m.label_text.split()) >= 2
    ]
    for s in segs:
        if s.kind == "label":
            continue
        near: dict[str, str] = {}
        above = _label_above(s.box, labels)
        if above:
            near["above"] = above
        right = [
            lb
            for lb in [*labels, *(m for m in inline if m.id != s.id)]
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
        groups: list[list[Word]] = []
        for line in sorted(page.lines, key=lambda ln: (ln.box.cy, -ln.box.x0)):
            all_words.extend(line.words)
            groups.extend(_split_segments(line.words))
        for group in _merge_value_runs(groups, page.number):
            sid = f"p{page.number}s{len(page_segments) + 1}"
            text, kind, refs = _mask_segment(group, page.number, refmap, f"ocr:{sid}", conf)
            seg = Segment(sid, page.number, _bbox(group), text, kind, refs)
            if kind == "mixed":
                printed = [
                    w for w in _order(group) if _is_printed(w, page.number) and re.search(r"\w", w.text)
                ]
                if printed:
                    seg.label_text, seg.label_box = " ".join(w.text for w in printed), _bbox(printed)
            page_segments.append(seg)
        _attach_near_labels(page_segments)
        page_boxes = _attach_checkbox_labels(page.number, page.marks, all_words)
        # A later page is sent only when something was filled in on it. Selection marks count only when they belong
        # to one of the form's option lists: OCR (notably the high-resolution mode) also reports list bullets of the
        # explanatory page as "selected" marks, and those are not answers.
        has_values = any(s.kind != "label" for s in page_segments) or any(
            c["selected"] and c["label"] in _OPTION_LABELS for c in page_boxes
        )
        if has_values or page.number == 1:
            segments.extend(page_segments)
            checkboxes.extend(page_boxes)
            included.append(page.number)
    return SafeDocument(
        segments=segments, checkboxes=checkboxes, pages_included=included, ref_confidence=conf
    )
