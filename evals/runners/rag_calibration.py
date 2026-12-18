"""Calibrate the live retrieval threshold on a labeled query set (one batched embedding call).

    GATEWAY_URL=... python -m evals.runners.rag_calibration --index-dir knowledge/index_live --confirm-live

24 in-scope questions (expected record id read from the source tables) + 12 out-of-scope questions (incl. health-
adjacent hard negatives). For every candidate threshold: in-scope kept rate (top score >= T and expected record in
top-4) vs out-of-scope rejected rate (top score < T). Writes evals/reports/rag_calibration_<mode>.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

from services.chat.app.rag import load_index
from shared.contracts.gateway import EmbeddingPurpose, EmbeddingRequest
from shared.gateway_client import GatewayClient

ROOT = Path(__file__).resolve().parents[2]
A, C, D, OPT, P, W = (
    "alternative_services",
    "communication_clinic_services",
    "dentel_services",
    "optometry_services",
    "pragrency_services",
    "workshops_services",
)
IN_SCOPE = [
    ("maccabi", "gold", "כמה הנחה על דיקור סיני?", f"{A}:r1"),
    ("clalit", "silver", "Is shiatsu covered?", f"{A}:r2"),
    ("meuhedet", "bronze", "רפלקסולוגיה", f"{A}:r3"),
    ("maccabi", "silver", "chiropractor treatments", f"{A}:r6"),
    ("clalit", "gold", "אבחון הפרעות דיבור לילד", f"{C}:r1"),
    ("meuhedet", "gold", "my son stutters, what therapy is available", f"{C}:r2"),
    ("maccabi", "bronze", "hearing rehabilitation", f"{C}:r6"),
    ("clalit", "bronze", "טיפול בבעיות בליעה", f"{C}:r4"),
    ("meuhedet", "silver", "ניקוי שיניים", f"{D}:r1"),
    ("maccabi", "gold", "root canal discount", f"{D}:r3"),
    ("clalit", "silver", "שתל שן", f"{D}:r4"),
    ("maccabi", "bronze", "teeth whitening", f"{D}:r6"),
    ("meuhedet", "gold", "משקפיים", f"{OPT}:r2"),
    ("clalit", "bronze", "laser eye surgery", f"{OPT}:r4"),
    ("maccabi", "silver", "טיפול ראייה לילדים", f"{OPT}:r6"),
    ("meuhedet", "bronze", "contact lenses", f"{OPT}:r3"),
    ("clalit", "gold", "סקירת מערכות", f"{P}:r3"),
    ("maccabi", "gold", "prenatal checkups during pregnancy", f"{P}:r1"),
    ("meuhedet", "silver", "ייעוץ תזונתי בהריון", f"{P}:r5"),
    ("clalit", "silver", "complications during pregnancy", f"{P}:r6"),
    ("maccabi", "bronze", "סדנה להפסקת עישון", f"{W}:r1"),
    ("meuhedet", "gold", "stress management workshop", f"{W}:r4"),
    ("clalit", "bronze", "סדנת סוכרת", f"{W}:r5"),
    ("maccabi", "silver", "סדנת פעילות גופנית", f"{W}:r3"),
]
OUT_OF_SCOPE = [
    "MRI scan price",
    "flu vaccine",
    "physiotherapy after knee surgery",
    "dermatologist appointment",
    "cataract surgery",
    "IVF fertility treatment",
    "חיסון שפעת",
    "ביטוח נסיעות לחו״ל",
    "what is the weather tomorrow",
    "מי זכה במונדיאל",
    "recommend a restaurant in Haifa",
    "איך מחדשים דרכון",
]


async def run(index_dir: Path) -> dict:
    index = load_index(index_dir)
    if index is None:
        raise SystemExit(f"index not found: {index_dir}")
    gw = GatewayClient(
        os.getenv("GATEWAY_URL", "http://127.0.0.1:8003"), token=os.getenv("GATEWAY_INTERNAL_TOKEN", "")
    )
    texts = [q for _, _, q, _ in IN_SCOPE] + OUT_OF_SCOPE
    emb = await gw.embed(EmbeddingRequest(purpose=EmbeddingPurpose.QUERY, inputs=texts))  # ONE call
    await gw.aclose()
    if emb.mode != index.mode:
        raise SystemExit("index/gateway mode mismatch")
    ins, oos = [], []
    for (hmo, tier, _q, rid), vec in zip(IN_SCOPE, emb.vectors, strict=False):
        hits = index.search(vec, hmo=hmo, tier=tier, top_k=4, threshold=-1.0)
        ids = [h.record["id"] for h in hits]
        expected = f"{rid}:{hmo}:{tier}"
        ins.append(
            {
                "expected": expected,
                "top_score": hits[0].score,
                "hit@1": ids[:1] == [expected],
                "hit@4": expected in ids,
                "expected_score": next((h.score for h in hits if h.record["id"] == expected), None),
            }
        )
    for vec in emb.vectors[len(IN_SCOPE) :]:
        hits = index.search(vec, hmo="maccabi", tier="gold", top_k=1, threshold=-1.0)
        oos.append({"top_score": hits[0].score})
    grid = []
    for t in [round(0.70 + i * 0.005, 3) for i in range(41)]:
        kept = sum(1 for r in ins if r["top_score"] >= t and r["hit@4"]) / len(ins)
        rejected = sum(1 for r in oos if r["top_score"] < t) / len(oos)
        grid.append(
            {
                "threshold": t,
                "in_scope_kept": round(kept, 4),
                "out_of_scope_rejected": round(rejected, 4),
                "balanced": round((kept + rejected) / 2, 4),
            }
        )
    # choose: maximize balanced accuracy, but never drop below 95% in-scope kept (missing real answers is worse)
    achievable = max(g["in_scope_kept"] for g in grid)  # bounded by hit@4, not by the threshold
    eligible = [g for g in grid if g["in_scope_kept"] >= 0.95 * achievable]
    best = max(eligible, key=lambda g: (g["out_of_scope_rejected"], g["threshold"]))
    return {
        "suite": "rag_calibration",
        "mode": emb.mode,
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "embedding_calls": 1,
        "embedding_input_tokens": emb.usage.input_tokens,
        "index_fingerprint": index.manifest.get("fingerprint"),
        "n_in_scope": len(ins),
        "n_out_of_scope": len(oos),
        "in_scope": {
            "hit@1": round(sum(r["hit@1"] for r in ins) / len(ins), 4),
            "hit@4": round(sum(r["hit@4"] for r in ins) / len(ins), 4),
            "top_score_min": min(r["top_score"] for r in ins),
            "top_score_max": max(r["top_score"] for r in ins),
        },
        "out_of_scope": {
            "top_score_min": min(r["top_score"] for r in oos),
            "top_score_max": max(r["top_score"] for r in oos),
            "scores": sorted(r["top_score"] for r in oos),
        },
        "in_scope_scores": sorted(r["top_score"] for r in ins),
        "chosen": best,
        "rule": "max balanced accuracy subject to in-scope kept >= 0.95",
        "grid": grid,
        "misses": [r["expected"] for r in ins if not r["hit@4"]],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--index-dir", default=str(ROOT / "knowledge" / "index_live"))
    ap.add_argument("--confirm-live", action="store_true")
    a = ap.parse_args()
    if "index_live" in a.index_dir and not a.confirm_live:
        raise SystemExit(
            "Live calibration uses 1 billed embedding call; pass --confirm-live (owner-approved)."
        )
    rep = asyncio.run(run(Path(a.index_dir)))
    out = ROOT / "evals" / "reports" / f"rag_calibration_{rep['mode']}.json"
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        json.dumps(
            {k: rep[k] for k in ("in_scope", "out_of_scope", "chosen", "misses")},
            ensure_ascii=False,
            indent=1,
        )
    )


if __name__ == "__main__":
    main()
