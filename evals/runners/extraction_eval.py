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


def cases(include_private: bool) -> list[tuple[str, Path, dict, bool]]:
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
    selected = cases(args.private)[: args.limit or None]
    per_doc, details, modes, latencies = [], [], set(), []
    calls = tokens_in = tokens_out = 0
    unknown_tokens = False
    for name, path, exp, private in selected:
        data = path.read_bytes()
        kind, _ = sniff_and_validate(data, max_bytes=10 * 1024 * 1024, max_pages=4)
        t0 = time.perf_counter()
        layout = await (ocr.analyze(data) if args.live else ocr.analyze(data, kind))
        form, report, mode = await extractor.extract(layout)
        latencies.append(round((time.perf_counter() - t0) * 1000))
        modes.add(mode)
        cmp = compare(exp["expected"], form)
        per_doc.append(cmp)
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
            "p50": lat[len(lat) // 2] if lat else None,
            "p95": lat[int(len(lat) * 0.95) - 1] if lat else None,
        },
        "provider": {
            "chat_calls": calls,
            "input_tokens": None if unknown_tokens else tokens_in,
            "output_tokens": None if unknown_tokens else tokens_out,
        },
        "cases": details,
    }


def write(report: dict, private: bool) -> Path:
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
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--confirm-live", action="store_true")
    ap.add_argument("--strategy", default="smart", choices=["smart", "mini_only", "full_only"])
    ap.add_argument("--limit", type=int, default=0)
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
