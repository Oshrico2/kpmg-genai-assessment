"""Compare standard Document Intelligence layout OCR with the ``ocrHighResolution`` add-on (OCR level, no LLM calls).

    python -m evals.runners.ocr_highres_compare --confirm-live --max-ocr 6 [--docs PATH ...]

For each document the standard layout comes from the local OCR cache (earlier approved runs); the high-resolution
layout is requested once (billed OCR call, capped by --max-ocr) and cached separately. Both are scored the same way:
how many ground-truth field values are readable in the OCR output (same rule as ``error_analysis``), plus the mean
word confidence. Field paths and counts only - values are never printed or written to the public report.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import time
import unicodedata
from pathlib import Path

from services.extraction.app.ocr.text_layer import layout_to_json, replay_layout_from_json
from shared.contracts.extraction import get_leaf, leaf_paths

ROOT = Path(__file__).resolve().parents[2]
STD = ROOT / "evals" / "private" / "ocr_cache"
HIGH = ROOT / "evals" / "private" / "ocr_cache_highres"
GT_DIRS = [
    ROOT / "evals" / "private" / "ground_truth",
    ROOT / "evals" / "fixtures" / "ground_truth",
    ROOT / "evals" / "private" / "unseen" / "ground_truth",
]
DEFAULT_DOCS = ["phase1_data/283_ex1.pdf", "phase1_data/283_ex2.pdf", "phase1_data/283_ex3.pdf"]


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).replace("״", '"').replace("׳", "'")
    return re.sub(r"[\s.,:;()\"'_\-/]", "", s).lower()


def score(layout, expected: dict) -> dict:
    words = [w for p in layout.pages for ln in p.lines for w in ln.words]
    tokens = {_norm(w.text) for w in words if _norm(w.text)}
    digits = "|".join(
        "".join(c for w in ln.words for c in w.text if c.isdigit()) for p in layout.pages for ln in p.lines
    )
    missing = []
    answerable = 0
    for path in leaf_paths():
        gt = get_leaf(expected, path)
        if not gt or path in ("gender", "accidentLocation", "medicalInstitutionFields.healthFundMember"):
            continue  # empty or checkbox fields are not text recognition
        answerable += 1
        if re.fullmatch(r"[\d:./\- ]+", gt):
            ok = re.sub(r"\D", "", gt) in digits
        else:
            parts = [_norm(p) for p in gt.split() if _norm(p)]
            ok = all(any(p == t or p in t for t in tokens) for p in parts)
        if not ok:
            missing.append(path)
    conf = [w.confidence for w in words if w.confidence is not None]
    return {
        "text_fields": answerable,
        "readable": answerable - len(missing),
        "not_readable": missing,
        "words": len(words),
        "mean_confidence": round(sum(conf) / len(conf), 4) if conf else None,
        "selected_marks": sum(m.selected for p in layout.pages for m in p.marks),
    }


def ground_truth(doc: Path) -> dict | None:
    for d in GT_DIRS:
        p = d / f"{doc.stem}.json"
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))["expected"]
    return None


async def main_async(a) -> dict:
    from services.extraction.app.config import get_settings
    from services.extraction.app.ocr.azure_di import AzureLayoutOCR

    s = get_settings()
    ocr = AzureLayoutOCR(
        s.di_endpoint, s.di_key.get_secret_value(), s.di_model_id, s.di_api_version, high_resolution=True
    )
    calls, rows = 0, []
    try:
        for rel in a.docs:
            doc = ROOT / rel
            data = doc.read_bytes()
            key = hashlib.sha256(data).hexdigest()
            expected = ground_truth(doc)
            std_path, high_path = STD / f"{key}.json", HIGH / f"{key}.json"
            if expected is None or not std_path.exists():
                print(f"skip {doc.name}: no ground truth or no cached standard OCR")
                continue
            if not high_path.exists():
                if calls >= a.max_ocr:
                    print(f"--max-ocr {a.max_ocr} reached; skipping {doc.name}")
                    continue
                calls += 1
                layout = await ocr.analyze(data)
                HIGH.mkdir(parents=True, exist_ok=True)
                high_path.write_text(json.dumps(layout_to_json(layout), ensure_ascii=False), encoding="utf-8")
            std = score(replay_layout_from_json(json.loads(std_path.read_text(encoding="utf-8"))), expected)
            high = score(replay_layout_from_json(json.loads(high_path.read_text(encoding="utf-8"))), expected)
            rows.append({"document": doc.name, "standard": std, "high_resolution": high})
            print(
                f"{doc.name}: standard {std['readable']}/{std['text_fields']} (conf {std['mean_confidence']}) | "
                f"high-res {high['readable']}/{high['text_fields']} (conf {high['mean_confidence']})"
            )
    finally:
        await ocr.aclose()
    tot = {
        k: {
            "readable": sum(r[k]["readable"] for r in rows),
            "text_fields": sum(r[k]["text_fields"] for r in rows),
        }
        for k in ("standard", "high_resolution")
    }
    return {
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "billed_ocr_calls": calls,
        "method": "ground-truth text values readable in the OCR output (checkbox fields excluded); no LLM involved",
        "totals": tot,
        "documents": rows,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--docs", nargs="*", default=DEFAULT_DOCS)
    ap.add_argument("--confirm-live", action="store_true")
    ap.add_argument("--max-ocr", type=int, default=0)
    a = ap.parse_args()
    if not a.confirm_live:
        raise SystemExit("Billed OCR calls. Re-run with --confirm-live after the owner approved a budget.")
    report = asyncio.run(main_async(a))
    out = ROOT / "evals" / "reports" / "ocr_highres_compare.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(report["totals"]), f"billed OCR calls: {report['billed_ocr_calls']} -> {out}")


if __name__ == "__main__":
    main()
