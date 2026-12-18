"""Field-level accuracy/completeness metrics for the 35-leaf form (documented in docs/EVALUATION.md)."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Any

from shared.contracts.extraction import get_leaf, leaf_paths


def norm(v: str) -> str:
    """Documented deterministic normalization: NFKC, trim, collapse whitespace, strip trailing period/comma."""
    v = unicodedata.normalize("NFKC", v or "")
    v = re.sub(r"\s+", " ", v).strip()
    return v.rstrip(".,")


def compare(expected: dict[str, Any], predicted: dict[str, Any]) -> dict[str, Any]:
    rows = []
    for path in leaf_paths():
        g, p = norm(get_leaf(expected, path)), norm(get_leaf(predicted, path))
        if g and p == g:
            outcome = "correct"
        elif g and not p:
            outcome = "missed"
        elif g and p != g:
            outcome = "wrong_value"
        elif not g and p:
            outcome = "false_fill"
        else:
            outcome = "correct_empty"
        rows.append({"path": path, "outcome": outcome})
    return {"fields": rows}


def aggregate(per_doc: list[dict[str, Any]]) -> dict[str, Any]:
    c: dict[str, int] = defaultdict(int)
    by_field: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for doc in per_doc:
        for r in doc["fields"]:
            c[r["outcome"]] += 1
            by_field[r["path"]][r["outcome"]] += 1
    answerable = c["correct"] + c["missed"] + c["wrong_value"]
    predicted_nonempty = c["correct"] + c["wrong_value"] + c["false_fill"]
    blank = c["correct_empty"] + c["false_fill"]

    def ratio(a: int, b: int) -> float | None:
        return round(a / b, 4) if b else None

    return {
        "documents": len(per_doc),
        "leaf_comparisons": sum(c.values()),
        "counts": dict(c),
        "denominators": {
            "answerable_fields": answerable,
            "predicted_nonempty": predicted_nonempty,
            "blank_fields": blank,
        },
        # Exact match on fields that have a value in the ground truth (blank fields do not inflate this)
        "exact_match_on_answerable": ratio(c["correct"], answerable),
        # Of the values the system produced, how many were exactly right
        "precision_nonempty": ratio(c["correct"], predicted_nonempty),
        # Completeness: observable (ground-truth non-empty) fields that were captured correctly
        "recall_nonempty": ratio(c["correct"], answerable),
        # Hallucination / false-fill rate on fields that are blank in the ground truth
        "false_fill_rate": ratio(c["false_fill"], blank),
        "all_leaves_exact": ratio(c["correct"] + c["correct_empty"], sum(c.values())),
        "per_field": {k: dict(v) for k, v in by_field.items()},
    }
