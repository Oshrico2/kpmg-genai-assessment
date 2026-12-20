"""Knowledge about National Insurance form 283 used by extraction (labels, anchors, output schema, mock mapper)."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from shared.contracts.extraction import empty_form, leaf_paths, set_leaf

LABELS_FILE = Path(__file__).with_name("form283_labels.json")
DOC_PREFIX = "DOCUMENT_JSON:"
REF_RE = re.compile(r"\[\[([WDET])(\d{1,4})_([a-z0-9]{4})\]\]")

# Printed label words that must always be treated as template text even if the label file is absent.
CORE_LABELS = frozenset(
    """שם משפחה פרטי ת.ז. ת.ז מין זכר נקבה תאריך לידה כתובת רחוב תא דואר מס' בית כניסה דירה יישוב מיקוד טלפון קווי
    נייד סוג העבודה הפגיעה בשעה בתאריך מקום התאונה במפעל אחר נסיבות תאור האיבר שנפגע חתימה המבקש מילוי הטופס קבלת
    בקופה יום חודש שנה כללית מאוחדת מכבי לאומית מהות אבחנות רפואיות 283 בל/""".split()
)


@lru_cache(maxsize=1)
def _template() -> dict[str, Any]:
    if LABELS_FILE.exists():
        return json.loads(LABELS_FILE.read_text(encoding="utf-8"))
    return {"words": [], "positioned_tokens": []}


@lru_cache(maxsize=1)
def label_words() -> frozenset[str]:
    return frozenset(set(CORE_LABELS) | set(_template().get("words", [])))


def is_template_token(page: int, text: str, cx: float, cy: float, tol: float = 2.5) -> bool:
    """A printed (pre-filled) form token at the same position as in the blank form, e.g. section numbers."""
    return any(
        t["page"] == page and t["text"] == text and abs(t["x"] - cx) <= tol and abs(t["y"] - cy) <= tol
        for t in _template().get("positioned_tokens", [])
    )


def _norm_label(word: str) -> str:
    """OCR engines differ: Hebrew gershayim/geresh vs ASCII quotes, trailing underscores, stray punctuation."""
    return word.replace("״", '"').replace("׳", "'").replace("_", "").strip(".,:;()\"'")


@lru_cache(maxsize=1)
def _norm_labels() -> frozenset[str]:
    return frozenset(_norm_label(w) for w in label_words())


def is_label_word(word: str) -> bool:
    if word in label_words():
        return True
    w = _norm_label(word)
    if not w:
        return True  # pure punctuation
    if len(w) == 1 and not w.isdigit():
        return True  # single letters/marks (ת. / ז. / ✗ / misread checkbox marks) carry no personal data
    labels = _norm_labels()
    if w in labels or (("/" in w) and all(_norm_label(p) in labels for p in w.split("/") if p)):
        return True
    # OCR sometimes glues a printed mark to the label next to it ("חתימהX": the X that marks where to sign).
    # A known label word (4+ letters) followed or preceded by at most two non-Hebrew, non-digit characters is still
    # the printed label - it must not become a filled-in value.
    for extra in (1, 2):
        if len(w) - extra < 4:
            break
        for label, mark in ((w[:-extra], w[-extra:]), (w[extra:], w[:extra])):
            if label in labels and not any(c.isdigit() or "\u0590" <= c <= "\u05ff" for c in mark):
                return True
    return False


# Field anchors: (label phrase, where the filled value usually is relative to the label in this RTL form)
ANCHORS: dict[str, tuple[str, str]] = {
    "lastName": ("שם משפחה", "below"),
    "firstName": ("שם פרטי", "below"),
    "idNumber": ("ת.ז.", "below"),
    "dateOfBirth": ("תאריך לידה", "below"),
    "address.street": ("רחוב", "below"),
    "address.houseNumber": ("מס' בית", "below"),
    "address.entrance": ("כניסה", "below"),
    "address.apartment": ("דירה", "below"),
    "address.city": ("יישוב", "below"),
    "address.postalCode": ("מיקוד", "below"),
    "landlinePhone": ("טלפון קווי", "below"),
    "mobilePhone": ("טלפון נייד", "below"),
    "jobType": ("סוג העבודה", "above"),
    "dateOfInjury": ("תאריך הפגיעה", "below"),
    "timeOfInjury": ("בשעה", "left"),
    "accidentAddress": ("כתובת מקום התאונה", "below"),
    "accidentDescription": ("נסיבות הפגיעה", "left"),
    "injuredBodyPart": ("האיבר שנפגע", "below"),
    "signature": ("חתימה", "left"),
    "formFillingDate": ("תאריך מילוי הטופס", "below"),
    "formReceiptDateAtClinic": ("תאריך קבלת הטופס בקופה", "below"),
}
CHECKBOX_FIELDS = {
    "gender": {"זכר", "נקבה"},
    "accidentLocation": {
        "במפעל",
        "ת. דרכים בעבודה",
        "ת. דרכים בדרך לעבודה/מהעבודה",
        "תאונה בדרך ללא רכב",
        "אחר",
    },
    "medicalInstitutionFields.healthFundMember": {"כללית", "מאוחדת", "מכבי", "לאומית"},
}
DATE_FIELDS = {"dateOfBirth", "dateOfInjury", "formFillingDate", "formReceiptDateAtClinic"}


def output_json_schema() -> dict[str, Any]:
    """Strict JSON schema (Azure OpenAI structured outputs) mirroring the exact canonical form."""

    def obj(template: dict[str, Any]) -> dict[str, Any]:
        props = {k: (obj(v) if isinstance(v, dict) else {"type": "string"}) for k, v in template.items()}
        return {
            "type": "object",
            "properties": props,
            "required": list(template),
            "additionalProperties": False,
        }

    return {
        "type": "json_schema",
        "json_schema": {"name": "form283", "strict": True, "schema": obj(empty_form())},
    }


# ---------------------------------------------------------------- offline mock mapper (labeled, heuristic)
def _segments(doc: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for page in doc.get("pages", []):
        for s in page.get("segments", []):
            out.append({**s, "page": page["page"]})
    return out


def _find_label(segs, phrase):
    words = phrase.split()
    for s in segs:
        if s["kind"] in ("label", "mixed") and all(w in s["text"].split() for w in words):
            return s
    return None


def _candidate(segs, label, direction, used):
    lx0, ly0, lx1, ly1 = label["box"]
    best, best_d = None, 1e9
    for s in segs:
        if s["page"] != label["page"] or s["kind"] != "value" or s["id"] in used:
            continue
        x0, y0, x1, y1 = s["box"]
        # RTL field boxes: a value sits under/left of its label and never extends far right of it
        in_column = x1 <= lx1 + 25 and x1 >= lx0 - 260
        if direction == "below" and 0 <= y0 - ly1 <= 45 and in_column:
            d = (y0 - ly1) + abs(x1 - lx1) / 3
        elif direction == "left" and abs((y0 + y1) / 2 - (ly0 + ly1) / 2) <= 16 and x1 <= lx0 + 5:
            d = lx0 - x1
        elif direction == "above" and 0 <= ly0 - y1 <= 35 and x0 <= lx1 and x1 >= lx0 - 120:
            d = ly0 - y1
        else:
            continue
        if d < best_d:
            best, best_d = s, d
    return best


def mock_map_document(messages) -> dict[str, Any]:
    """Heuristic label-proximity mapping used ONLY by the offline mock provider (not model quality)."""
    doc: dict[str, Any] = {}
    for m in messages:
        content = getattr(m, "content", None) or ""
        if content.startswith(DOC_PREFIX):
            doc = json.loads(content[len(DOC_PREFIX) :])
    result = empty_form()
    segs = _segments(doc)
    used: set[str] = set()
    for path, (phrase, direction) in ANCHORS.items():
        label = _find_label(segs, phrase)
        if not label:
            continue
        cand = _candidate(segs, label, direction, used)
        if not cand:
            continue
        used.add(cand["id"])
        refs = REF_RE.findall(cand["text"])
        tokens = [f"[[{k}{n}_{x}]]" for k, n, x in refs]
        if path in DATE_FIELDS:
            if len(tokens) == 3:
                set_leaf(result, f"{path}.day", tokens[0])
                set_leaf(result, f"{path}.month", tokens[1])
                set_leaf(result, f"{path}.year", tokens[2])
            continue
        set_leaf(
            result,
            path,
            cand["text"]
            if path in ("accidentDescription", "accidentAddress", "address.city")
            else " ".join(tokens),
        )
    for page in doc.get("pages", []):
        for cb in page.get("checkboxes", []):
            if not cb.get("selected"):
                continue
            for path, labels in CHECKBOX_FIELDS.items():
                if cb.get("label") in labels:
                    set_leaf(result, path, cb["label"])
    assert len(leaf_paths(result)) == 35
    return result
