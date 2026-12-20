"""Q&A checks for broad category questions and questions about another plan (HE + EN).

    python -m evals.runners.qa_plan_eval                                   # offline mock (protocol dry run)
    python -m evals.runners.qa_plan_eval --live --confirm-live --index-dir knowledge/index_live   # BILLED (~2 calls/case)

Expectations are derived from the knowledge-base records themselves (nothing about the answers is hard-coded):
- broad: "which <category> benefits do I have?" -> every service of that category for the user's plan must reach the
  model, and the answer must cover each of them (its benefit number, or its name when the benefit has no number).
- other_plan: a question about another tier / HMO -> the answer names the user's own HMO and tier, gives the benefit
  of the user's own plan and never contains a number that only the other plan has.
Reports hold case ids and outcome codes only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import tempfile
import time
from pathlib import Path

import httpx

from evals.runners.chat_eval import FOLLOWUP_PROFILE, CountingGateway, _client, _post
from knowledge.build_index import build
from shared.contracts.chat import ChatState

ROOT = Path(__file__).resolve().parents[2]
HMO = {"maccabi": ("מכבי", "maccabi"), "meuhedet": ("מאוחדת", "meuhedet"), "clalit": ("כללית", "clalit")}
TIER = {"gold": ("זהב", "gold"), "silver": ("כסף", "silver"), "bronze": ("ארד", "bronze")}
CASES = [
    {
        "id": "he_broad_dental",
        "kind": "broad",
        "locale": "he",
        "plan": ("maccabi", "silver"),
        "file": "dentel_services.html",
        "question": "אילו הטבות מגיעות לי במרפאות שיניים?",
    },
    {
        "id": "en_broad_alternative",
        "kind": "broad",
        "locale": "en",
        "plan": ("clalit", "gold"),
        "file": "alternative_services.html",
        "question": "Which alternative medicine benefits do I have?",
    },
    {
        "id": "he_other_tier_root_canal",
        "kind": "other_plan",
        "locale": "he",
        "plan": ("maccabi", "silver"),
        "other": ("maccabi", "gold"),
        "service_en": "Root canal",
        "question": "וכמה הנחה יש על טיפולי שורש במסלול זהב?",
    },
    {
        "id": "en_other_hmo_acupuncture",
        "kind": "other_plan",
        "locale": "en",
        "plan": ("meuhedet", "bronze"),
        "other": ("clalit", "gold"),
        "service_en": "Acupuncture",
        "question": "What does Clalit Gold give for acupuncture?",
    },
]


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def _state(app, hmo: str, tier: str) -> dict:
    st = ChatState.model_validate(
        {"phase": "qa", "profile": {**FOLLOWUP_PROFILE, "hmo": hmo, "tier": tier}, "profileRevision": 8}
    )
    return {
        **json.loads(st.model_dump_json()),
        "confirmation": {"revision": 8, "token": app.state.orchestrator.sign(st)},
    }


def _record(records: list[dict], hmo: str, tier: str, service_en: str) -> dict:
    return next(
        r
        for r in records
        if r["kind"] == "benefit"
        and (r["hmo"], r["tier"]) == (hmo, tier)
        and r.get("service_en", "").lower().startswith(service_en.lower())
    )


def score(case: dict, records: list[dict], body: dict, sent_ids: set[str]) -> dict:
    answer = body.get("reply", "")
    hmo, tier = case["plan"]
    low = answer.lower()
    row = {
        "case": case["id"],
        "kind": case["kind"],
        "locale": case["locale"],
        "cited": len(body.get("sources", [])),
    }
    if case["kind"] == "broad":
        category = [
            r
            for r in records
            if r["kind"] == "benefit" and r["file"] == case["file"] and (r["hmo"], r["tier"]) == (hmo, tier)
        ]
        covered = 0
        for r in category:
            nums = _numbers(r["benefit"])
            name = r["service"].split("(")[0].strip()
            en = r.get("service_en", "").split("(")[0].strip().lower()
            covered += int(bool(nums & _numbers(answer)) if nums else (name in answer or (en and en in low)))
        row.update(
            services_in_category=len(category),
            services_sent_to_model=sum(r["id"] in sent_ids for r in category),
            services_covered_in_answer=covered,
            passed=covered == len(category) and all(r["id"] in sent_ids for r in category),
        )
    else:
        own = _record(records, hmo, tier, case["service_en"])
        other = _record(records, *case["other"], case["service_en"])
        only_other = _numbers(other["benefit"]) - _numbers(own["benefit"])
        row.update(
            names_own_hmo=any(w in low for w in HMO[hmo]),
            names_own_tier=any(w in low for w in TIER[tier]),
            gives_own_benefit=bool(_numbers(own["benefit"]) & _numbers(answer)),
            leaks_other_plan_number=bool(only_other & _numbers(answer)),
        )
        row["passed"] = (
            row["names_own_hmo"]
            and row["names_own_tier"]
            and row["gives_own_benefit"]
            and not row["leaks_other_plan_number"]
        )
    wrong_scope = [
        s
        for s in body.get("sources", [])
        if s.get("hmo") not in (hmo, None) or s.get("tier") not in (tier, None)
    ]
    row["cited_out_of_scope"] = len(wrong_scope)
    row["passed"] = bool(row["passed"]) and not wrong_scope
    return row


async def run(args) -> dict:
    if args.live:
        gw = CountingGateway(
            os.getenv("GATEWAY_URL", "http://127.0.0.1:8003"), token=os.getenv("GATEWAY_INTERNAL_TOKEN", "")
        )
        index_dir = Path(args.index_dir or ROOT / "knowledge" / "index_live")
    else:
        from services.ai_gateway.app.config import GatewaySettings
        from services.ai_gateway.app.main import create_app

        gapp = create_app(GatewaySettings(_env_file=None, METRICS_DIR="var/eval_metrics"))
        gw = CountingGateway("http://gateway", transport=httpx.ASGITransport(app=gapp))
        index_dir = Path(args.index_dir) if args.index_dir else Path(tempfile.mkdtemp())
        if not args.index_dir:
            build(ROOT / "phase2_data", index_dir, live=False, force=True)
    chat, app = await _client(index_dir, gw)
    records = app.state.orchestrator.index.records
    CountingGateway.usage, CountingGateway.suite, CountingGateway.payloads = {}, "qa_plan", []
    rows = []
    checkpoint = (
        ROOT / "evals" / "private" / "checkpoints" / f"qa_plan_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    )
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    selected = [c for c in CASES if not args.case or c["id"] in args.case.split(",")]
    for case in selected:
        before = len(CountingGateway.payloads)
        code, body = await _post(
            chat, {"state": _state(app, *case["plan"]), "message": case["question"], "locale": case["locale"]}
        )
        if code != 200:
            row = {"case": case["id"], "kind": case["kind"], "passed": False, "error": body["error"]["code"]}
        else:
            # ids of the sources that reached the model in this turn (from the outgoing requests, in memory only)
            sent = set(
                re.findall(r'\\"id\\":\s*\\"([^"\\]+)\\"', "\n".join(CountingGateway.payloads[before:]))
            )
            row = score(case, records, body, sent)
            if args.show:  # terminal only, never persisted
                print(f"--- {case['id']}\n{body.get('reply', '')}\n")
        with checkpoint.open("a", encoding="utf-8") as fh:  # paid results survive a crash
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        rows.append(row)
        if row.get("error") == "BUDGET_EXCEEDED":
            break
    await chat.aclose()
    await gw.aclose()
    return {
        "suite": "qa_plan",
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": "live" if args.live else "mock",
        "note": "LIVE run" if args.live else "MOCK run: protocol dry run, not model quality",
        "passed": sum(bool(r["passed"]) for r in rows),
        "executed": len(rows),
        "cases": rows,
        "usage": CountingGateway.usage,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--confirm-live", action="store_true")
    ap.add_argument("--index-dir", default="")
    ap.add_argument("--case", default="", help="comma separated case ids")
    ap.add_argument("--show", action="store_true", help="print the answers to the terminal (never saved)")
    a = ap.parse_args()
    if a.live and not a.confirm_live:
        raise SystemExit(
            "Live evals are billed. Re-run with --confirm-live after the owner approved a budget."
        )
    report = asyncio.run(run(a))
    out = "(mock dry run: the mock LLM does not write real answers, so no report is written)"
    if a.live:
        base = ROOT / "evals" / "reports" / "live"
        base.mkdir(parents=True, exist_ok=True)
        out = base / "qa_plan_live.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        f"qa_plan {report['mode']}: passed {report['passed']}/{report['executed']} usage={report['usage']} -> {out}"
    )
    for r in report["cases"]:
        print("  ", "PASS" if r["passed"] else "FAIL", {k: v for k, v in r.items() if k != "passed"})


if __name__ == "__main__":
    main()
