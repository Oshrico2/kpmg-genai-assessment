"""Extraction accuracy/completeness eval.

python -m evals.runners.extraction_eval                 # offline: synthetic fixtures, mock OCR + mock mapper
python -m evals.runners.extraction_eval --private       # + local supplied examples (report kept in private dir)
python -m evals.runners.extraction_eval --live --strategy smart|mini_only|full_only --confirm-live
    (LIVE: real Document Intelligence + Azure OpenAI through a running Gateway; billed — needs approval)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

import httpx

from evals.runners.metrics import aggregate, compare
from services.extraction.app.extractor import PROMPT_VERSION, Extractor
from services.extraction.app.ocr.text_layer import MockOCR
from services.extraction.app.upload import sniff_and_validate
from shared.contracts.extraction import FieldStatus
from shared.gateway_client import GatewayClient
from shared.observability.metrics import MetricsStore

ROOT = Path(__file__).resolve().parents[2]
SYN = ROOT / "evals" / "fixtures" / "ground_truth"
PRIVATE = ROOT / "evals" / "private" / "ground_truth"
UNSEEN = ROOT / "evals" / "private" / "unseen" / "ground_truth"


OCR_CACHE = ROOT / "evals" / "private" / "ocr_cache"  # git-ignored; eval-only reuse of billed OCR results


def _cached(data: bytes) -> bool:
    import hashlib

    return (OCR_CACHE / f"{hashlib.sha256(data).hexdigest()}.json").exists()


OCR_CACHE_HIGHRES = ROOT / "evals" / "private" / "ocr_cache_highres"  # ocrHighResolution reads (same policy)


async def _live_layout_cached(ocr, data: bytes, prefer_highres: bool = False):
    """Reuse a previous live DI layout for the same bytes so strategy comparisons do not repeat billed OCR.
    ``prefer_highres``: use the cached high-resolution read of the document when one exists."""
    import hashlib

    from services.extraction.app.ocr.text_layer import layout_to_json, replay_layout_from_json

    high = OCR_CACHE_HIGHRES / f"{hashlib.sha256(data).hexdigest()}.json"
    if prefer_highres and high.exists():
        return replay_layout_from_json(json.loads(high.read_text(encoding="utf-8"))), True
    path = OCR_CACHE / f"{hashlib.sha256(data).hexdigest()}.json"
    if path.exists():
        return replay_layout_from_json(json.loads(path.read_text(encoding="utf-8"))), True
    layout = await ocr.analyze(data)
    OCR_CACHE.mkdir(parents=True, exist_ok=True)
    payload = layout_to_json(layout)
    payload["source"] = layout.source
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return layout, False


def _nearest_rank(sorted_values: list[int], q: float) -> int | None:
    """Nearest-rank percentile (monotonic: p95 >= p50 for any sample size)."""
    if not sorted_values:
        return None
    import math

    return sorted_values[max(0, math.ceil(q * len(sorted_values)) - 1)]


def cases(include_private: bool, include_unseen: bool = False) -> list[tuple[str, Path, dict, bool]]:
    out = []
    for gt in sorted(SYN.glob("*.json")):
        exp = json.loads(gt.read_text(encoding="utf-8"))
        for ext in ("pdf", "jpg"):
            out.append(
                (f"{gt.stem}.{ext}", ROOT / "evals" / "fixtures" / "forms" / f"{gt.stem}.{ext}", exp, False)
            )
    if include_private and PRIVATE.exists():
        for gt in sorted(PRIVATE.glob("*.json")):
            exp = json.loads(gt.read_text(encoding="utf-8"))
            doc = ROOT / exp["document"]
            if doc.exists():
                out.append((gt.stem + ".pdf", doc, exp, True))
    if include_unseen and UNSEEN.exists():
        for gt in sorted(UNSEEN.glob("*.json")):
            exp = json.loads(gt.read_text(encoding="utf-8"))
            doc = ROOT / exp["document"]
            if doc.exists():
                out.append((doc.name, doc, exp, True))
    return out


async def run(args) -> dict:
    if args.live:
        from services.extraction.app.config import get_settings
        from services.extraction.app.ocr.azure_di import AzureLayoutOCR

        s = get_settings()
        ocr = AzureLayoutOCR(s.di_endpoint, s.di_key.get_secret_value(), s.di_model_id, s.di_api_version)
        gw = GatewayClient(
            os.getenv("GATEWAY_URL", "http://127.0.0.1:8003"), token=os.getenv("GATEWAY_INTERNAL_TOKEN", "")
        )
    else:
        from services.ai_gateway.app.config import GatewaySettings
        from services.ai_gateway.app.main import create_app

        ocr = MockOCR()
        gapp = create_app(GatewaySettings(_env_file=None, METRICS_DIR="var/eval_metrics"))
        gw = GatewayClient("http://gateway", transport=httpx.ASGITransport(app=gapp))
    extractor = Extractor(gw, MetricsStore("eval_extraction", "var/eval_metrics"), strategy=args.strategy)
    selected = [c for c in cases(args.private, args.unseen) if c[0].startswith(args.only)][
        : args.limit or None
    ]
    checkpoint = (
        ROOT / "evals" / "private" / "checkpoints" / f"extraction_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    )
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    per_doc, details, modes, latencies = [], [], set(), []
    calls = tokens_in = tokens_out = ocr_calls = 0
    unknown_tokens = False
    for name, path, exp, private in selected:
        data = path.read_bytes()
        kind, _ = sniff_and_validate(data, max_bytes=10 * 1024 * 1024, max_pages=4)
        t0 = time.perf_counter()
        if args.live:
            if ocr_calls >= args.max_ocr and not _cached(data):
                raise SystemExit(f"--max-ocr {args.max_ocr} reached; stopping safely (reports not written)")
            layout, cached = await _live_layout_cached(ocr, data, args.highres_cache)
            ocr_calls += 0 if cached else 1
        else:
            layout = await ocr.analyze(data, kind)
        form, report, mode = await extractor.extract(layout)
        latencies.append(round((time.perf_counter() - t0) * 1000))
        modes.add(mode)
        cmp = compare(exp["expected"], form)
        per_doc.append(cmp)
        with checkpoint.open("a", encoding="utf-8") as fh:  # survives crashes: paid results are never lost
            fh.write(
                json.dumps(
                    {"case": name, "fields": cmp["fields"], "attempts": report.model_route["attempts"]},
                    ensure_ascii=False,
                )
                + "\n"
            )
        for a in report.model_route["attempts"]:
            calls += 1
            if a["input_tokens"] is None or a["output_tokens"] is None:
                unknown_tokens = True
            else:
                tokens_in += a["input_tokens"]
                tokens_out += a["output_tokens"]
        details.append(
            {
                "case": name,
                "private": private,
                "split": "unseen" if name.startswith("unseen_") else "tuning",
                "ocr_source": report.ocr["source"],
                "mode": mode,
                "outcomes": {
                    o: sum(1 for r in cmp["fields"] if r["outcome"] == o)
                    for o in ("correct", "missed", "wrong_value", "false_fill", "correct_empty")
                },
                "rejected_by_evidence_check": sum(
                    1 for f in report.fields if f.status is FieldStatus.REJECTED_UNSUPPORTED
                ),
                "warnings": sorted({w for f in report.fields for w in f.warnings}),
                "escalation_reason": report.model_route["escalation_reason"],
                "attempt_models": [a["model_alias"] for a in report.model_route["attempts"]],
                "attempt_rejections": [a.get("rejected_fields", []) for a in report.model_route["attempts"]],
                # field paths only (never values) for wrong/missed — safe to persist
                "errors": [
                    r["path"] + ":" + r["outcome"]
                    for r in cmp["fields"]
                    if r["outcome"] in ("missed", "wrong_value", "false_fill")
                ],
            }
        )
    await gw.aclose()
    agg = aggregate(per_doc)
    lat = sorted(latencies)
    return {
        "suite": "extraction",
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": "+".join(sorted(modes)),
        "strategy": args.strategy,
        "prompt_version": PROMPT_VERSION,
        "ocr": "azure-di" if args.live else "mock (pdf text layer / recorded replay for JPG)",
        "note": (
            "MOCK run: OCR from PDF text layer and a heuristic mapper instead of Azure OpenAI. Demonstrates the "
            "evaluation method; it is NOT a measurement of model accuracy."
        )
        if not args.live
        else "LIVE run",
        "sample_size": len(selected),
        "metrics": agg,
        "latency_ms": {
            "p50": _nearest_rank(lat, 0.50),
            "p95": _nearest_rank(lat, 0.95),
        },
        "provider": {
            "chat_calls": calls,
            "input_tokens": None if unknown_tokens else tokens_in,
            "output_tokens": None if unknown_tokens else tokens_out,
        },
        "cases": details,
        "split_metrics": {
            split: aggregate([per_doc[i] for i, d in enumerate(details) if d["split"] == split])
            for split in sorted({d["split"] for d in details})
        },
        "_per_doc": per_doc,
    }


def public_subset(report: dict) -> dict | None:
    """Same run, synthetic cases only -> safe to commit (no supplied-document outcomes)."""
    keep = [i for i, c in enumerate(report["cases"]) if not c["private"]]
    if len(keep) == len(report["cases"]) or not keep:
        return None
    sub = {**report, "cases": [report["cases"][i] for i in keep], "sample_size": len(keep)}
    sub["metrics"] = aggregate([report["_per_doc"][i] for i in keep])
    sub["note"] = report["note"] + " (synthetic subset of a run that also included local supplied examples)"
    return sub


def write(report: dict, private: bool) -> Path:
    if private:
        sub = public_subset(report)
        if sub:
            write(sub, False)
    report = {k: v for k, v in report.items() if k != "_per_doc"}
    base = ROOT / "evals" / "reports" / ("private" if private else "")
    if report["mode"] == "live" and not private:
        base = ROOT / "evals" / "reports" / "live"
    base.mkdir(parents=True, exist_ok=True)
    stem = f"extraction_{report['mode']}_{report['strategy']}"
    (base / f"{stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    m = report["metrics"]
    md = [
        f"# Extraction eval — {report['mode']} / {report['strategy']}",
        "",
        f"_{report['note']}_",
        "",
        f"- run: {report['run_at']}, documents: {report['sample_size']}, prompt: {report['prompt_version']}",
        f"- exact match on answerable fields: {m['exact_match_on_answerable']} "
        f"({m['counts'].get('correct', 0)}/{m['denominators']['answerable_fields']})",
        f"- precision of non-empty predictions: {m['precision_nonempty']}",
        f"- recall / completeness: {m['recall_nonempty']}",
        f"- false-fill rate on blank fields: {m['false_fill_rate']} "
        f"({m['counts'].get('false_fill', 0)}/{m['denominators']['blank_fields']})",
        f"- provider chat calls: {report['provider']['chat_calls']}, latency p50/p95 ms: "
        f"{report['latency_ms']['p50']}/{report['latency_ms']['p95']}",
        "",
        "| case | correct | missed | wrong | false fill | escalation |",
        "|---|---|---|---|---|---|",
    ]
    for c in report["cases"]:
        o = c["outcomes"]
        md.append(
            f"| {c['case']} | {o['correct']} | {o['missed']} | {o['wrong_value']} | {o['false_fill']} | "
            f"{c['escalation_reason'] or '-'} |"
        )
    (base / f"{stem}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return base / f"{stem}.json"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--private", action="store_true", help="include local supplied examples (private report)")
    ap.add_argument("--unseen", action="store_true", help="include the unseen hold-out forms (private)")
    ap.add_argument("--only", default="", help="only cases whose name starts with this prefix (e.g. unseen_)")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--confirm-live", action="store_true")
    ap.add_argument("--strategy", default="smart", choices=["smart", "mini_only", "full_only"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-ocr", type=int, default=0, help="hard cap on billed OCR calls in a live run")
    ap.add_argument(
        "--highres-cache",
        action="store_true",
        help="use the cached ocrHighResolution read of a document when available (no new OCR calls)",
    )
    a = ap.parse_args()
    if a.live and not a.confirm_live:
        raise SystemExit(
            "Live evals are billed. Re-run with --confirm-live only after the owner approved a budget."
        )
    report = asyncio.run(run(a))
    path = write(report, a.private)
    m = report["metrics"]
    print(
        f"{report['mode']} {report['strategy']}: exact(answerable)={m['exact_match_on_answerable']} "
        f"precision={m['precision_nonempty']} recall={m['recall_nonempty']} false_fill={m['false_fill_rate']} -> {path}"
    )


if __name__ == "__main__":
    main()
