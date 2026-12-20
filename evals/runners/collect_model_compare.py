"""Head-to-head of the collection phase on GPT-4o mini (with escalation) vs GPT-4o (CHAT_COLLECT_MODEL).

    python -m evals.runners.collect_model_compare                      # offline mock (protocol dry run)
    python -m evals.runners.collect_model_compare --live --confirm-live --max-calls 26     # BILLED

Runs the same conversation-context scenarios (prepared browser state + the user's next message, scored in code by
``chat_context_cases.score``) once per model, alternating models case by case so a call cap cuts both equally.
Default cases are the unlabelled-answer scenarios - the only kind where the default model failed in earlier live
rounds. Reports hold case ids, outcome codes and call counts only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
import time
from pathlib import Path

import httpx

from evals.fixtures.chat_context_cases import CASES, score
from evals.runners.chat_eval import CountingGateway, _post
from knowledge.build_index import build
from services.chat.app.config import ChatSettings
from services.chat.app.main import create_app as chat_app

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES = [
    "en_unlabeled_id_then_card",
    "he_unlabeled_id_then_card",
    "en_unlabeled_card_then_id",
    "he_unlabeled_age_hmo_tier",
]
MODELS = ("mini", "full")


async def run(args) -> dict:
    if args.live:
        gw = CountingGateway(
            os.getenv("GATEWAY_URL", "http://127.0.0.1:8003"), token=os.getenv("GATEWAY_INTERNAL_TOKEN", "")
        )
    else:
        from services.ai_gateway.app.config import GatewaySettings
        from services.ai_gateway.app.main import create_app

        gapp = create_app(GatewaySettings(_env_file=None, METRICS_DIR="var/eval_metrics"))
        gw = CountingGateway("http://gateway", transport=httpx.ASGITransport(app=gapp))
    index_dir = Path(tempfile.mkdtemp())
    build(
        ROOT / "tests" / "fixtures" / "kb", index_dir, live=False, force=True
    )  # collection never reads the index
    clients = {}
    for model in MODELS:
        s = ChatSettings(
            _env_file=None,
            KNOWLEDGE_INDEX_DIR=str(index_dir),
            METRICS_DIR="var/eval_metrics",
            CHAT_STATE_SECRET="eval",
            CHAT_COLLECT_MODEL=model,
        )
        clients[model] = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=chat_app(s, gateway=gw)), base_url="http://chat", timeout=120
        )
    CountingGateway.usage, CountingGateway.payloads = {}, []
    wanted = args.case.split(",") if args.case else DEFAULT_CASES
    cases = [c for cid in wanted for c in CASES if c["id"] == cid]
    checkpoint = (
        ROOT / "evals" / "private" / "checkpoints" / f"collect_models_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    )
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    rows: dict[str, list[dict]] = {m: [] for m in MODELS}
    stopped = None

    def calls() -> int:
        return sum(u["chat_calls"] + u["embedding_calls"] for u in CountingGateway.usage.values())

    for case in cases:
        # a full case pair needs up to ~8 calls (2 models x up to 4 rounds); stop BEFORE starting a pair we cannot finish
        if args.max_calls and calls() + 8 > args.max_calls:
            stopped = f"call cap: {calls()} used, next pair could exceed {args.max_calls}"
            break
        for model in MODELS:
            CountingGateway.suite = model
            before = calls()
            state, replies, error = json.loads(json.dumps(case["state"])), [], None
            t0 = time.perf_counter()
            for msg in case["turns"]:
                code, body = await _post(
                    clients[model], {"state": state, "message": msg, "locale": case["locale"]}
                )
                if code != 200:
                    error = body["error"]["code"]
                    break
                state = body["state"]
                replies.append(body["reply"])
            row = {
                **score(case, state, replies, error),
                "provider_calls": calls() - before,
                "latency_ms": round((time.perf_counter() - t0) * 1000),
            }
            with checkpoint.open("a", encoding="utf-8") as fh:  # paid results survive a crash
                fh.write(json.dumps({"model": model, **row}, ensure_ascii=False) + "\n")
            rows[model].append(row)
            if args.show:  # terminal only, never persisted
                print(f"--- {model} {case['id']}: {replies[-1] if replies else error}")
    for c in clients.values():
        await c.aclose()
    await gw.aclose()
    summary = {
        m: {
            "cases": len(rs),
            "passed": sum(r["passed"] for r in rs),
            "provider_calls": sum(r["provider_calls"] for r in rs),
            "calls_by_model": CountingGateway.usage.get(m, {}).get("models", {}),
            "escalations": CountingGateway.usage.get(m, {}).get("escalations", 0),
            "input_tokens": CountingGateway.usage.get(m, {}).get("input_tokens", 0),
            "output_tokens": CountingGateway.usage.get(m, {}).get("output_tokens", 0),
            "median_latency_ms": sorted(r["latency_ms"] for r in rs)[len(rs) // 2] if rs else None,
        }
        for m, rs in rows.items()
    }
    return {
        "suite": "collect_model_compare",
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": "live" if args.live else "mock",
        "note": "LIVE run (each case once per model - a small sample)"
        if args.live
        else "MOCK run: protocol dry run, not model quality",
        "stopped_early": stopped,
        "summary": summary,
        "cases": rows,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--confirm-live", action="store_true")
    ap.add_argument("--case", default="", help="comma separated context case ids")
    ap.add_argument(
        "--max-calls", type=int, default=0, help="stop before a case pair could exceed this many calls"
    )
    ap.add_argument(
        "--show", action="store_true", help="print the last reply per case to the terminal (never saved)"
    )
    a = ap.parse_args()
    if a.live and not a.confirm_live:
        raise SystemExit(
            "Live evals are billed. Re-run with --confirm-live after the owner approved a budget."
        )
    report = asyncio.run(run(a))
    out = "(mock dry run: no report written)"
    if a.live:
        base = ROOT / "evals" / "reports" / "live"
        base.mkdir(parents=True, exist_ok=True)
        out = base / "collect_model_compare_live.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        f"collect_model_compare {report['mode']}: {json.dumps(report['summary'])} stopped={report['stopped_early']} -> {out}"
    )
    for m, rs in report["cases"].items():
        for r in rs:
            print(
                "  ",
                m,
                "PASS" if r["passed"] else "FAIL",
                r["case"],
                r["wrong_or_missing_fields"],
                r["provider_calls"],
                r["error"],
            )


if __name__ == "__main__":
    main()
