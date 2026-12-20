"""Compare an extraction result with expected values, field by field (all 35 fields). Offline, no Azure calls.

    python scripts/compare_extraction.py EXPECTED.json ACTUAL.json

EXPECTED: the 35-field JSON you consider correct (or a ground-truth file with an "expected" object).
ACTUAL:   the JSON downloaded from the Document Extraction page ("Download JSON"), or a full API response
          (the "data" object is used).

Scoring is the same as in docs/EVALUATION.md: values are compared after trimming / collapsing whitespace only.
Exit code 0 when every field matches, 1 otherwise.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals.runners.metrics import compare, norm  # noqa: E402
from shared.contracts.extraction import CanonicalForm, get_leaf, leaf_paths  # noqa: E402

MARK = {
    "correct": "ok",
    "correct_empty": "ok (empty)",
    "missed": "MISSED",
    "wrong_value": "WRONG",
    "false_fill": "FALSE FILL",
}


def load(path: str) -> dict:
    obj = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("expected", "data"):  # ground-truth file / full API response
        if isinstance(obj, dict) and isinstance(obj.get(key), dict):
            obj = obj[key]
            break
    return CanonicalForm.model_validate(
        obj
    ).model_dump()  # fails loudly if the 35-field structure is not exact


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    expected, actual = load(sys.argv[1]), load(sys.argv[2])
    rows = compare(expected, actual)["fields"]
    width = max(len(p) for p in leaf_paths())
    for r in rows:
        exp, act = norm(get_leaf(expected, r["path"])), norm(get_leaf(actual, r["path"]))
        line = f"{r['path']:<{width}}  {MARK[r['outcome']]:<11}"
        if r["outcome"] not in ("correct", "correct_empty"):
            line += f"  expected={exp!r}  actual={act!r}"
        print(line)
    n = {k: sum(r["outcome"] == k for r in rows) for k in MARK}
    answerable = n["correct"] + n["missed"] + n["wrong_value"]
    errors = n["missed"] + n["wrong_value"] + n["false_fill"]
    print(
        f"\nfields: {len(rows)} | correct {n['correct']}/{answerable} filled fields | "
        f"correctly empty {n['correct_empty']} | wrong {n['wrong_value']} | missed {n['missed']} | "
        f"false fills {n['false_fill']} | structure: exact 35-field format"
    )
    print("RESULT:", "ALL 35 FIELDS MATCH" if not errors else f"{errors} FIELD(S) DIFFER")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
