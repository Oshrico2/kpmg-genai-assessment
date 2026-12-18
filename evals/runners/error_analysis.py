"""Per-field error attribution: OCR error vs LLM (mapping) error.

    python -m evals.runners.error_analysis [--report evals/reports/private/extraction_live_smart.json]

For every field that a live run got wrong/missed/false-filled, check whether the ground-truth value is readable in the
cached Azure DI layout of that document (local cache from an approved live run; no new calls):
- ``ocr_error``   : the ground-truth value (all its words/digits) is NOT present in the OCR output.
- ``llm_error``   : the value is present in the OCR output, but the model mapped it wrong or left it empty.
- ``false_fill``  : ground truth is empty but a value was produced (model/mapping error by definition).
Outputs a private per-document report and a public aggregate (field paths + counts only, no values).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from services.extraction.app.ocr.text_layer import replay_layout_from_json
from shared.contracts.extraction import get_leaf

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "evals" / "private" / "ocr_cache"


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).replace("״", '"').replace("׳", "'")
    return re.sub(r"[\s.,:;()\"'_\-/]", "", s).lower()


def ocr_tokens(doc: Path) -> tuple[set[str], str] | None:
    path = CACHE / f"{hashlib.sha256(doc.read_bytes()).hexdigest()}.json"
    if not path.exists():
        return None
    layout = replay_layout_from_json(json.loads(path.read_text(encoding="utf-8")))
    words = [w.text for p in layout.pages for ln in p.lines for w in ln.words]
    # digits are only "readable" if they occur within a single OCR line (lines joined by a separator)
    digits_concat = "|".join(
        "".join(c for w in ln.words for c in w.text if c.isdigit()) for p in layout.pages for ln in p.lines
    )
    return {_norm(w) for w in words if _norm(w)}, digits_concat


def readable(value: str, tokens: set[str], digits_concat: str) -> bool:
    if not value:
        return True
    if value.replace(" ", "").isdigit() or re.fullmatch(r"[\d:./\- ]+", value):
        d = re.sub(r"\D", "", value)
        return d in digits_concat
    parts = [_norm(p) for p in re.split(r"\s+", value) if _norm(p)]
    return all(any(p == t or p in t for t in tokens) for p in parts)


def gt_for(case: str) -> tuple[dict, Path] | None:
    stem, ext = case.rsplit(".", 1)
    for d in (
        ROOT / "evals" / "fixtures" / "ground_truth",
        ROOT / "evals" / "private" / "ground_truth",
        ROOT / "evals" / "private" / "unseen" / "ground_truth",
    ):
        p = d / f"{stem}.json"
        if p.exists():
            g = json.loads(p.read_text(encoding="utf-8"))
            doc = ROOT / g["document"].replace("(pdf|jpg)", ext)
            if not doc.exists():
                doc = p.parent.parent / "forms" / f"{stem}.{ext}"
            return g["expected"], doc
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default=str(ROOT / "evals/reports/private/extraction_live_smart.json"))
    a = ap.parse_args()
    report = json.loads(Path(a.report).read_text(encoding="utf-8"))
    per_field: dict[str, Counter] = defaultdict(Counter)
    totals: Counter = Counter()
    docs = []
    for case in report["cases"]:
        found = gt_for(case["case"])
        if not found:
            continue
        expected, doc = found
        ocr = ocr_tokens(doc)
        if ocr is None:
            continue
        tokens, digits_concat = ocr
        rows = []
        for err in case["errors"]:
            path, outcome = err.rsplit(":", 1)
            gt = get_leaf(expected, path)
            if outcome == "false_fill":
                cls = "false_fill"
            else:
                # date parts are judged together with the whole date
                probe = gt
                if path.split(".")[-1] in ("day", "month", "year"):
                    base = path.rsplit(".", 1)[0]
                    d = {k: get_leaf(expected, f"{base}.{k}") for k in ("day", "month", "year")}
                    probe = d["day"] + d["month"] + d["year"]
                cls = "llm_error" if readable(probe, tokens, digits_concat) else "ocr_error"
            per_field[path][cls] += 1
            totals[cls] += 1
            rows.append({"path": path, "outcome": outcome, "attribution": cls})
        docs.append({"case": case["case"], "errors": rows})
    out = {
        "source_report": Path(a.report).name,
        "run_at": report.get("run_at"),
        "strategy": report.get("strategy"),
        "totals": dict(totals),
        "per_field": {k: dict(v) for k, v in sorted(per_field.items())},
        "method": "OCR error = ground-truth value not present in the cached DI output; otherwise LLM/mapping error",
    }
    priv = ROOT / "evals" / "reports" / "private"
    priv.mkdir(parents=True, exist_ok=True)
    stem = f"error_analysis_{report.get('strategy')}"
    (priv / f"{stem}.json").write_text(json.dumps({**out, "documents": docs}, ensure_ascii=False, indent=1))
    (ROOT / "evals" / "reports" / f"{stem}_aggregate.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1)
    )
    print(json.dumps(out["totals"]), "\n", json.dumps(out["per_field"], ensure_ascii=False, indent=0))


if __name__ == "__main__":
    main()
