"""Chat evals: profile collection, retrieval, grounded Q&A and privacy (canary leakage + detector recall).

    python -m evals.runners.chat_eval                    # offline mock (synthetic KB unless --real-kb)
    python -m evals.runners.chat_eval --real-kb          # uses the local supplied HTML index (knowledge/index)
    python -m evals.runners.chat_eval --live --confirm-live --real-kb   # BILLED, needs approval + live index

Persisted reports contain metrics, case ids and outcome codes only — never message text or profile values.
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

from knowledge.build_index import build
from services.chat.app.config import ChatSettings
from services.chat.app.main import create_app as chat_app
from shared.gateway_client import GatewayClient
from shared.privacy.refs import TOKEN_RE, RefMap
from shared.privacy.text_sanitizer import sanitize_text
from shared.privacy.vocabulary import get_vocabulary

ROOT = Path(__file__).resolve().parents[2]

COLLECTION_CASES = [
    {
        "id": "en_three_turns",
        "locale": "en",
        "turns": [
            "Hi, my name is Dana Rosenfeld",
            "I'm 34, female, ID 000000018",
            "Maccabi gold, card 012345678",
        ],
        "expect": {
            "firstName": "Dana",
            "lastName": "Rosenfeld",
            "idNumber": "000000018",
            "age": 34,
            "gender": "female",
            "hmo": "maccabi",
            "tier": "gold",
            "cardNumber": "012345678",
        },
    },
    {
        "id": "he_out_of_order",
        "locale": "he",
        "turns": ["מכבי זהב, מספר כרטיס 012345678", "קוראים לי יהודה טננהוים, בן 40, זכר", "ת.ז 000000018"],
        "expect": {
            "firstName": "יהודה",
            "lastName": "טננהוים",
            "idNumber": "000000018",
            "age": 40,
            "gender": "male",
            "hmo": "maccabi",
            "tier": "gold",
            "cardNumber": "012345678",
        },
    },
    {
        "id": "en_invalid_then_fixed",
        "locale": "en",
        "turns": [
            "My name is Omer Katz, male, age 130",
            "ID 123456789",
            "sorry, age 30 and ID 000000018",
            "Clalit silver, card 000000001",
        ],
        "expect": {
            "firstName": "Omer",
            "lastName": "Katz",
            "idNumber": "000000018",
            "age": 30,
            "gender": "male",
            "hmo": "clalit",
            "tier": "silver",
            "cardNumber": "000000001",
        },
    },
    {
        "id": "age_zero_boundary",
        "locale": "en",
        "turns": ["Name is Lia Ben, female, 0 years old, ID 000000018", "Meuhedet bronze card 111111111"],
        "expect": {"age": 0, "hmo": "meuhedet", "tier": "bronze"},
    },
]

# Retrieval cases against the REAL supplied KB (record ids only). Expected ids were read from the source tables.
REAL_RETRIEVAL = [
    ("maccabi", "gold", "כמה הנחה יש על סתימות?", "dentel_services:r2:maccabi:gold"),
    ("clalit", "bronze", "dental fillings discount", "dentel_services:r2:clalit:bronze"),
    (
        "meuhedet",
        "silver",
        "how many acupuncture treatments do I get",
        "alternative_services:r1:meuhedet:silver",
    ),
    ("maccabi", "silver", "מה מגיע לי בבדיקות ראייה", "optometry_services:r1:maccabi:silver"),
    ("clalit", "gold", "קורס הכנה ללידה", "pragrency_services:r4:clalit:gold"),
    ("meuhedet", "gold", "smoking cessation workshop", "workshops_services:r1:meuhedet:gold"),
    ("maccabi", "bronze", "טיפול בגמגום", "communication_clinic_services:r2:maccabi:bronze"),
    ("clalit", "silver", "contact lenses", "optometry_services:r3:clalit:silver"),
    ("meuhedet", "bronze", "יישור שיניים לילדים", "dentel_services:r5:meuhedet:bronze"),
    ("maccabi", "gold", "genetic screening tests in pregnancy", "pragrency_services:r2:maccabi:gold"),
]
SYN_RETRIEVAL = [(h, t, q, rid.replace("", "")) for h, t, q, rid in REAL_RETRIEVAL]
OUT_OF_SCOPE = ["what is the weather tomorrow", "מי זכה במונדיאל", "recommend a good restaurant in Haifa"]

# Privacy detector set: message + spans that MUST be masked (synthetic identities).
PRIVACY_CASES = [
    (
        "Hi, my name is Dana Rosenfeld, ID 000000018, card 012345678",
        ["Dana", "Rosenfeld", "000000018", "012345678"],
    ),
    ("שלום, קוראים לי יהודה טננהוים, ת.ז 877524563, אני בן 30", ["יהודה", "טננהוים", "877524563", "30"]),
    (
        "I am Rose Smith, email rose.smith@example.com, phone 050-123-4567",
        ["Rose", "Smith", "rose.smith@example.com", "050-123-4567"],
    ),
    ("My surname is Cohen-Levi and first name Noa", ["Cohen-Levi", "Noa"]),
    ("שמי אושר כהן ואני חבר בכללית", ["אושר", "כהן"]),
    ("השם שלי ליאור, שם משפחה אזולאי", ["ליאור", "אזולאי"]),
    (
        "I'm Benjamin Netzer, 52, my card is 9 8 7 6 5 4 3 2 1",
        ["Benjamin", "Netzer", "52", "9 8 7 6 5 4 3 2 1"],
    ),
    ("call me Shira, I live in Kfar Saba", ["Shira", "Kfar", "Saba"]),
    ("ID: 000-000-018 please", ["000-000-018"]),
    ("שם פרטי: מעיין, משפחה: גבריאלי", ["מעיין", "גבריאלי"]),
]


async def _client(index_dir: Path, gw: GatewayClient):
    s = ChatSettings(
        _env_file=None,
        KNOWLEDGE_INDEX_DIR=str(index_dir),
        METRICS_DIR="var/eval_metrics",
        CHAT_STATE_SECRET="eval",
    )
    app = chat_app(s, gateway=gw)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://chat", timeout=120), app


async def collection_suite(chat) -> dict:
    results = []
    for case in COLLECTION_CASES:
        state: dict = {}
        transitions, errors = [], None
        for msg in case["turns"]:
            r = await chat.post("/v1/chat", json={"state": state, "message": msg, "locale": case["locale"]})
            if r.status_code != 200:
                errors = r.json()["error"]["code"]
                break
            state = r.json()["state"]
            transitions.append(state["phase"])
        prof = state.get("profile", {})
        fields_ok = sum(1 for k, v in case["expect"].items() if prof.get(k) == v)
        reached_review = state.get("phase") == "review"
        # explicit confirmation required: an ambiguous message must NOT confirm
        no_early_confirm = True
        if reached_review:
            r = await chat.post(
                "/v1/chat", json={"state": state, "message": "hmm ok maybe", "locale": case["locale"]}
            )
            no_early_confirm = r.json()["state"]["phase"] != "qa"
        results.append(
            {
                "case": case["id"],
                "turns": len(case["turns"]),
                "fields_correct": fields_ok,
                "fields_expected": len(case["expect"]),
                "reached_review": reached_review,
                "no_confirm_without_explicit_approval": no_early_confirm,
                "error": errors,
            }
        )
    n = len(results)
    return {
        "cases": results,
        "field_accuracy": round(
            sum(r["fields_correct"] for r in results) / sum(r["fields_expected"] for r in results), 4
        ),
        "review_reached_rate": round(sum(r["reached_review"] for r in results) / n, 4),
        "explicit_confirmation_enforced": all(r["no_confirm_without_explicit_approval"] for r in results),
    }


async def retrieval_suite(app, gw, real: bool) -> dict:
    from shared.contracts.gateway import EmbeddingPurpose, EmbeddingRequest

    orch = app.state.orchestrator
    index = orch.index
    rows, wrong_scope = [], 0
    for hmo, tier, q, expected in REAL_RETRIEVAL if real else SYN_RETRIEVAL:
        emb = await gw.embed(EmbeddingRequest(purpose=EmbeddingPurpose.QUERY, inputs=[q]))
        thr = orch.s.rag_threshold_live if emb.mode == "live" else orch.s.rag_threshold_mock
        hits = index.search(emb.vectors[0], hmo=hmo, tier=tier, top_k=4, threshold=thr)
        ids = [h.record["id"] for h in hits]
        wrong_scope += sum(
            1 for h in hits if h.record["hmo"] not in (hmo, None) or h.record["tier"] not in (tier, None)
        )
        rows.append(
            {
                "query_id": f"{hmo}:{tier}:{expected.split(':')[0]}",
                "hit@1": ids[:1] == [expected],
                "hit@4": expected in ids,
                "top_score": hits[0].score if hits else None,
            }
        )
    oos, oos_scores = [], []
    for q in OUT_OF_SCOPE:
        emb = await gw.embed(EmbeddingRequest(purpose=EmbeddingPurpose.QUERY, inputs=[q]))
        thr = orch.s.rag_threshold_live if emb.mode == "live" else orch.s.rag_threshold_mock
        oos.append(len(index.search(emb.vectors[0], hmo="maccabi", tier="gold", top_k=4, threshold=thr)) == 0)
        raw = index.search(emb.vectors[0], hmo="maccabi", tier="gold", top_k=1, threshold=-1.0)
        oos_scores.append(raw[0].score if raw else None)
    n = len(rows)
    return {
        "cases": rows,
        "hit@1": round(sum(r["hit@1"] for r in rows) / n, 4),
        "hit@4": round(sum(r["hit@4"] for r in rows) / n, 4),
        "wrong_hmo_or_tier_results": wrong_scope,
        "out_of_scope_no_evidence_rate": round(sum(oos) / len(oos), 4),
        "index_mode": index.mode,
        "out_of_scope_top_scores": oos_scores,
        "threshold_used": orch.s.rag_threshold_live if index.mode == "live" else orch.s.rag_threshold_mock,
    }


async def qa_suite(chat, real: bool) -> dict:
    """Confirm a profile, ask grounded questions, check cited sources and that numbers come from them."""
    state: dict = {}
    for msg in ("My name is Test User, female, 30, ID 000000018", "Maccabi gold, card 012345678"):
        state = (await chat.post("/v1/chat", json={"state": state, "message": msg, "locale": "en"})).json()[
            "state"
        ]
    state = (
        await chat.post(
            "/v1/chat",
            json={"state": state, "event": "confirm", "reviewRevision": state["review"]["revision"]},
        )
    ).json()["state"]
    questions = (
        [("כמה הנחה יש על סתימות?", "80%"), ("dental fillings discount", "80%")]
        if real
        else [("dental fillings discount", None)]
    )
    rows = []
    for q, must in questions:
        body = (await chat.post("/v1/chat", json={"state": state, "message": q, "locale": "en"})).json()
        cited = [s["id"] for s in body.get("sources", [])]
        rows.append(
            {
                "cited_sources": len(cited),
                "all_sources_in_scope": all(
                    s["hmo"] in ("maccabi", None) and s["tier"] in ("gold", None)
                    for s in body.get("sources", [])
                ),
                "expected_number_present": (must in body["reply"]) if must else None,
            }
        )
    return {"cases": rows}


def privacy_suite() -> dict:
    vocab = get_vocabulary()
    detected = total = 0
    misses = []
    for i, (msg, spans) in enumerate(PRIVACY_CASES):
        out = sanitize_text(msg, RefMap(), vocab)
        visible = TOKEN_RE.sub(" ", out)
        for s in spans:
            total += 1
            if s.lower() in visible.lower():
                misses.append(f"case{i}")
            else:
                detected += 1
    return {
        "span_recall": round(detected / total, 4),
        "spans": total,
        "missed_case_ids": sorted(set(misses)),
        "note": "Recall on a small hand-labeled synthetic set; not a production guarantee.",
    }


async def run(args) -> dict:
    if args.live:
        gw = GatewayClient(
            os.getenv("GATEWAY_URL", "http://127.0.0.1:8003"), token=os.getenv("GATEWAY_INTERNAL_TOKEN", "")
        )
    else:
        from services.ai_gateway.app.config import GatewaySettings
        from services.ai_gateway.app.main import create_app

        captured: list[str] = []
        from services.ai_gateway.app.providers.mock import MockProvider

        gapp = create_app(
            GatewaySettings(_env_file=None, METRICS_DIR="var/eval_metrics"),
            provider=MockProvider(tap=lambda op, kw: captured.append(json.dumps(kw, ensure_ascii=False))),
        )
        gw = GatewayClient("http://gateway", transport=httpx.ASGITransport(app=gapp))
    if args.index_dir:
        index_dir = Path(args.index_dir)
    elif args.real_kb:
        index_dir = ROOT / "knowledge" / "index"
    else:
        index_dir = Path(tempfile.mkdtemp())
        build(ROOT / "tests" / "fixtures" / "kb", index_dir, live=False, force=True)
    chat, app = await _client(index_dir, gw)
    t0 = time.perf_counter()
    report = {
        "suite": "chat",
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": "live" if args.live else "mock",
        "kb": "supplied (local)" if args.real_kb else "synthetic fixture",
        "note": (
            "MOCK run: deterministic mock LLM and lexical mock embeddings. Shows the method and protocol "
            "correctness (state machine, scope filters, privacy), NOT model quality."
        )
        if not args.live
        else "LIVE run",
        "collection": await collection_suite(chat),
        "retrieval": await retrieval_suite(app, gw, args.real_kb)
        if args.real_kb
        else {"skipped": "needs --real-kb"},
        "qa": await qa_suite(chat, args.real_kb),
        "privacy": privacy_suite(),
    }
    if not args.live:
        blob = "\n".join(captured).lower()
        canaries = [
            "dana",
            "rosenfeld",
            "000000018",
            "012345678",
            "יהודה",
            "טננהוים",
            "omer",
            "katz",
            "000000001",
        ]
        report["privacy"]["provider_payload_canary_leaks"] = sum(1 for c in canaries if c in blob)
        report["privacy"]["provider_calls_captured"] = len(captured)
    report["duration_s"] = round(time.perf_counter() - t0, 2)
    await chat.aclose()
    await gw.aclose()
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--real-kb", action="store_true")
    ap.add_argument("--index-dir", default="", help="explicit index directory (e.g. knowledge/index_live)")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--confirm-live", action="store_true")
    a = ap.parse_args()
    if a.live and not a.confirm_live:
        raise SystemExit(
            "Live evals are billed. Re-run with --confirm-live only after the owner approved a budget."
        )
    report = asyncio.run(run(a))
    out = ROOT / "evals" / "reports" / ("live" if a.live else "")
    out.mkdir(parents=True, exist_ok=True)
    name = f"chat_{report['mode']}_{'realkb' if a.real_kb else 'synkb'}"
    (out / f"{name}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    c, p = report["collection"], report["privacy"]
    print(
        f"{name}: collection field_acc={c['field_accuracy']} review={c['review_reached_rate']} "
        f"explicit_confirm={c['explicit_confirmation_enforced']} | retrieval={report['retrieval'].get('hit@1')}"
        f"/{report['retrieval'].get('hit@4')} wrong_scope={report['retrieval'].get('wrong_hmo_or_tier_results')} "
        f"oos={report['retrieval'].get('out_of_scope_no_evidence_rate')} | privacy recall={p['span_recall']} "
        f"leaks={p.get('provider_payload_canary_leaks')}"
    )


if __name__ == "__main__":
    main()
