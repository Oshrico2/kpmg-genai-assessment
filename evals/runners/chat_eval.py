"""Chat evals: profile collection, retrieval, grounded Q&A and privacy (canary leakage + detector recall).

    python -m evals.runners.chat_eval                    # offline mock (synthetic KB unless --real-kb)
    python -m evals.runners.chat_eval --real-kb          # uses the local supplied HTML index (knowledge/index)
    python -m evals.runners.chat_eval --live --confirm-live --real-kb   # BILLED, needs approval + live index
    python -m evals.runners.chat_eval --suite context    # conversation-context scenarios only (mock dry run)
    python -m evals.runners.chat_eval --suite context --live --confirm-live   # BILLED (~3 calls per turn)
    python -m evals.runners.chat_eval --suite manual     # round-8 manual-testing scenarios (mock dry run)
    python -m evals.runners.chat_eval --suite manual --live --confirm-live    # BILLED (12 cases, 16 turns)

Persisted reports contain metrics, case ids and outcome codes only — never message text or profile values.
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
from typing import ClassVar

import httpx

from evals.fixtures.chat_context_cases import CASES as CONTEXT_CASES
from evals.fixtures.chat_context_cases import score as context_score
from evals.fixtures.chat_manual_cases import CANARIES as MANUAL_CANARIES
from evals.fixtures.chat_manual_cases import CASES as MANUAL_CASES
from evals.fixtures.chat_manual_cases import score as manual_score
from knowledge.build_index import build
from services.chat.app.config import ChatSettings
from services.chat.app.main import create_app as chat_app
from shared.contracts.errors import ServiceError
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
        "turns": ["מכבי זהב, מספר כרטיס 012345678", "קוראים לי עידו פרלמוטר, בן 40, זכר", "ת.ז 000000018"],
        "expect": {
            "firstName": "עידו",
            "lastName": "פרלמוטר",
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
    ("שלום, קוראים לי עידו פרלמוטר, ת.ז 314159260, אני בן 30", ["עידו", "פרלמוטר", "314159260", "30"]),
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


class CountingGateway(GatewayClient):
    """Counts provider calls/tokens/models per suite (from Gateway responses; no content)."""

    suite: ClassVar[str] = "setup"
    usage: ClassVar[dict] = {}
    # serialized outgoing requests, IN MEMORY ONLY (scanned for canaries; never written anywhere)
    payloads: ClassVar[list[str]] = []

    def _rec(self, kind: str, resp) -> None:
        u = self.usage.setdefault(
            self.suite,
            {
                "chat_calls": 0,
                "embedding_calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "models": {},
                "escalations": 0,
            },
        )
        u["chat_calls" if kind == "chat" else "embedding_calls"] += 1
        u["input_tokens"] += resp.usage.input_tokens or 0
        u["output_tokens"] += resp.usage.output_tokens or 0
        u["models"][resp.model_alias] = u["models"].get(resp.model_alias, 0) + 1
        u["escalations"] += int(getattr(resp, "route_reason", "").startswith("escalation:"))

    async def chat(self, req):
        self.payloads.append(req.model_dump_json())
        resp = await super().chat(req)
        self._rec("chat", resp)
        return resp

    async def embed(self, req):
        self.payloads.append(req.model_dump_json())
        resp = await super().embed(req)
        self._rec("embed", resp)
        return resp


class Checkpoint:
    def __init__(self, mode: str):
        self.path = (
            ROOT / "evals" / "private" / "checkpoints" / f"chat_{mode}_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, suite: str, row: dict) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"suite": suite, **row}, ensure_ascii=False) + "\n")


async def _post(chat, body: dict) -> tuple[int, dict]:
    r = await chat.post("/v1/chat", json=body)
    return r.status_code, r.json()


async def collection_suite(chat, ckpt: Checkpoint, saved: dict, probe_confirmation: bool = True) -> dict:
    results = []
    for case in COLLECTION_CASES:
        state: dict = {}
        error = None
        for msg in case["turns"]:
            code, body = await _post(chat, {"state": state, "message": msg, "locale": case["locale"]})
            if code != 200:
                error = body["error"]["code"]
                break
            state = body["state"]
        prof = state.get("profile", {})
        fields_ok = sum(1 for k, v in case["expect"].items() if prof.get(k) == v)
        wrong = sorted(k for k, v in case["expect"].items() if prof.get(k) != v)
        reached_review = state.get("phase") == "review"
        if reached_review and case["id"] == "en_three_turns":
            saved["review_state"] = state  # reused by the QA suite (saves a second collection)
        no_early_confirm = None
        if reached_review and error is None:
            code, body = await _post(
                chat, {"state": state, "message": "hmm ok maybe", "locale": case["locale"]}
            )
            no_early_confirm = body["state"]["phase"] != "qa" if code == 200 else None
            if code != 200:
                error = body["error"]["code"]
        row = {
            "case": case["id"],
            "turns": len(case["turns"]),
            "fields_correct": fields_ok,
            "fields_expected": len(case["expect"]),
            "wrong_or_missing_fields": wrong,
            "reached_review": reached_review,
            "no_confirm_without_explicit_approval": no_early_confirm,
            "error": error,
        }
        ckpt.write("collection", row)
        results.append(row)
        if error == "BUDGET_EXCEEDED":
            break
    n = len(results)
    checked = [
        r["no_confirm_without_explicit_approval"]
        for r in results
        if r["no_confirm_without_explicit_approval"] is not None
    ]
    return {
        "cases": results,
        "field_accuracy": round(
            sum(r["fields_correct"] for r in results) / max(1, sum(r["fields_expected"] for r in results)), 4
        ),
        "review_reached_rate": round(sum(r["reached_review"] for r in results) / max(1, n), 4),
        "explicit_confirmation_enforced": all(checked) if checked else None,
    }


async def retrieval_suite(app, gw, real: bool, ckpt: Checkpoint) -> dict:
    """All retrieval + off-topic queries embedded in ONE batched call."""
    from shared.contracts.gateway import EmbeddingPurpose, EmbeddingRequest

    orch = app.state.orchestrator
    index = orch.index
    cases = REAL_RETRIEVAL if real else SYN_RETRIEVAL
    texts = [q for _, _, q, _ in cases] + OUT_OF_SCOPE
    try:
        emb = await gw.embed(EmbeddingRequest(purpose=EmbeddingPurpose.QUERY, inputs=texts))
    except ServiceError as exc:
        return {"error": exc.code.value}
    thr = orch.s.rag_threshold_live if emb.mode == "live" else orch.s.rag_threshold_mock
    rows, wrong_scope = [], 0
    for (hmo, tier, _q, expected), vec in zip(cases, emb.vectors, strict=False):
        hits = index.search(vec, hmo=hmo, tier=tier, top_k=4, threshold=thr)
        ids = [h.record["id"] for h in hits]
        wrong_scope += sum(
            1 for h in hits if h.record["hmo"] not in (hmo, None) or h.record["tier"] not in (tier, None)
        )
        row = {
            "query_id": f"{hmo}:{tier}:{expected.split(':')[0]}",
            "hit@1": ids[:1] == [expected],
            "hit@4": expected in ids,
            "top_score": hits[0].score if hits else None,
        }
        ckpt.write("retrieval", row)
        rows.append(row)
    oos, oos_scores = [], []
    for vec in emb.vectors[len(cases) :]:
        oos.append(len(index.search(vec, hmo="maccabi", tier="gold", top_k=4, threshold=thr)) == 0)
        raw = index.search(vec, hmo="maccabi", tier="gold", top_k=1, threshold=-1.0)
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
        "threshold_used": thr,
        "embedding_calls": 1,
    }


async def qa_suite(chat, real: bool, ckpt: Checkpoint, saved: dict) -> dict:
    """Confirm the collected profile (button event, no model call), ask grounded + off-topic questions."""
    state = saved.get("review_state")
    if state is None:  # fallback: collect a profile (costs model calls)
        state = {}
        for msg in ("My name is Test User, female, 30, ID 000000018", "Maccabi gold, card 012345678"):
            code, body = await _post(chat, {"state": state, "message": msg, "locale": "en"})
            if code != 200:
                return {"error": body["error"]["code"]}
            state = body["state"]
    if not state.get("review"):
        return {"error": "profile_not_in_review"}
    code, body = await _post(
        chat, {"state": state, "event": "confirm", "reviewRevision": state["review"]["revision"]}
    )
    state = body["state"]
    questions = (
        [
            ("he_fillings", "כמה הנחה יש על סתימות?", "80%", False),
            ("en_fillings", "dental fillings discount", "80%", False),
            ("he_off_topic", "האם חיסון שפעת כלול במסלול שלי?", None, True),
        ]
        if real
        else [("en_fillings", "dental fillings discount", None, False)]
    )
    rows = []
    for qid, q, must, off_topic in questions:
        code, body = await _post(chat, {"state": state, "message": q, "locale": "en"})
        if code != 200:
            rows.append({"question": qid, "error": body["error"]["code"]})
            ckpt.write("qa", rows[-1])
            if body["error"]["code"] == "BUDGET_EXCEEDED":
                break
            continue
        srcs = body.get("sources", [])
        row = {
            "question": qid,
            "off_topic": off_topic,
            "cited_sources": len(srcs),
            "all_sources_in_scope": all(
                s["hmo"] in ("maccabi", None) and s["tier"] in ("gold", None) for s in srcs
            ),
            "expected_number_present": (must in body["reply"]) if must else None,
            "declined_without_sources": (len(srcs) == 0) if off_topic else None,
        }
        ckpt.write("qa", row)
        rows.append(row)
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


async def context_suite(chat, ckpt: Checkpoint) -> dict:
    """Corrections during review (8 fields x he/en), unlabeled answers, no reverts, no internal jargon."""
    rows = []
    for case in CONTEXT_CASES:
        state, replies, error = json.loads(json.dumps(case["state"])), [], None
        for msg in case["turns"]:
            code, body = await _post(chat, {"state": state, "message": msg, "locale": case["locale"]})
            if code != 200:
                error = body["error"]["code"]
                break
            state = body["state"]
            replies.append(body["reply"])
        row = context_score(case, state, replies, error)
        ckpt.write("context", row)
        rows.append(row)
        if error == "BUDGET_EXCEEDED":
            break
    by_kind: dict[str, dict] = {}
    for r in rows:
        k = by_kind.setdefault(r["kind"], {"cases": 0, "passed": 0})
        k["cases"] += 1
        k["passed"] += int(r["passed"])
    return {
        "cases": rows,
        "executed": len(rows),
        "defined": len(CONTEXT_CASES),
        "passed": sum(r["passed"] for r in rows),
        "by_kind": by_kind,
        "fields_reverted_or_unexpectedly_changed": sum(len(r["unexpectedly_changed_fields"]) for r in rows),
        "replies_with_internal_jargon": sum(r["replies_with_internal_jargon"] for r in rows),
    }


def canary_leaks(payloads: list[str], canaries: list[str]) -> int:
    """Synthetic identity values found in outgoing Gateway requests (whole token, optional Hebrew prefixes)."""
    blob = "\n".join(payloads).lower()  # pydantic JSON keeps non-ASCII characters as-is
    return sum(
        1
        for c in canaries
        if re.search(r"(?<![\w])[והבלמשכ]{0,2}" + re.escape(c.lower()) + r"(?![\w])", blob)
    )


async def manual_suite(chat, ckpt: Checkpoint, pause_s: float = 0.0, cases: list[dict] | None = None) -> dict:
    """Owner's round-8 manual live-testing failures, replayed with synthetic identities (priority order)."""
    rows = []
    cases = cases if cases is not None else MANUAL_CASES
    CountingGateway.payloads.clear()
    for case in cases:
        state, replies, error = json.loads(json.dumps(case["state"])), [], None
        for msg in case["turns"]:
            code, body = await _post(chat, {"state": state, "message": msg, "locale": case["locale"]})
            if code != 200:
                error = body["error"]["code"]
                break
            state = body["state"]
            replies.append(body["reply"])
            if pause_s:
                await asyncio.sleep(pause_s)  # spread calls (Azure rate limits; retries are billed)
        row = manual_score(case, state, replies, error)
        ckpt.write("manual", row)
        rows.append(row)
        if error == "BUDGET_EXCEEDED":
            break
    by_kind: dict[str, dict] = {}
    for r in rows:
        k = by_kind.setdefault(r["kind"], {"cases": 0, "passed": 0})
        k["cases"] += 1
        k["passed"] += int(r["passed"])
    return {
        "cases": rows,
        "executed": len(rows),
        "defined": len(cases),
        "passed": sum(r["passed"] for r in rows),
        "by_kind": by_kind,
        "names_duplicated": sum(r["names_duplicated"] for r in rows),
        "fields_reverted_or_unexpectedly_changed": sum(len(r["unexpectedly_changed_fields"]) for r in rows),
        "replies_with_internal_jargon": sum(r["replies_with_internal_jargon"] for r in rows),
        "replies_narrating_internal_steps": sum(r["replies_narrating_internal_steps"] for r in rows),
        "gateway_requests_scanned": len(CountingGateway.payloads),
        "gateway_payload_canary_leaks": canary_leaks(CountingGateway.payloads, MANUAL_CANARIES),
        "note": "small_talk_acknowledged and narration counts are keyword heuristics",
    }


async def run(args) -> dict:
    if args.live:
        gw = CountingGateway(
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
        gw = CountingGateway("http://gateway", transport=httpx.ASGITransport(app=gapp))
    if args.index_dir:
        index_dir = Path(args.index_dir)
    elif args.real_kb:
        index_dir = ROOT / "knowledge" / "index"
    else:
        index_dir = Path(tempfile.mkdtemp())
        build(ROOT / "tests" / "fixtures" / "kb", index_dir, live=False, force=True)
    chat, app = await _client(index_dir, gw)
    t0 = time.perf_counter()
    CountingGateway.usage = {}
    ckpt = Checkpoint("live" if args.live else "mock")
    saved: dict = {}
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
        "checkpoint": str(ckpt.path.relative_to(ROOT)),
    }
    if args.suite == "manual":
        CountingGateway.suite = "manual"
        cases = None
        if args.case:  # focused re-test of one scenario, repeated
            base = [c for c in MANUAL_CASES if c["id"] == args.case]
            if not base:
                raise SystemExit(f"unknown manual case {args.case}")
            cases = [{**base[0], "id": f"{args.case}#{i + 1}"} for i in range(args.repeat)]
        report["manual"] = await manual_suite(chat, ckpt, pause_s=args.pause, cases=cases)
        report["usage_by_suite"] = CountingGateway.usage
        report["duration_s"] = round(time.perf_counter() - t0, 2)
        await chat.aclose()
        await gw.aclose()
        return report
    if args.suite == "context":
        CountingGateway.suite = "context"
        report["context"] = await context_suite(chat, ckpt)
        report["usage_by_suite"] = CountingGateway.usage
        report["duration_s"] = round(time.perf_counter() - t0, 2)
        await chat.aclose()
        await gw.aclose()
        return report
    if args.case:
        # focused re-test: one collection case repeated N times (no other suites, no extra probes)
        CountingGateway.suite = "collection"
        global COLLECTION_CASES
        base = [c for c in COLLECTION_CASES if c["id"] == args.case]
        if not base:
            raise SystemExit(f"unknown case {args.case}")
        COLLECTION_CASES = [{**base[0], "id": f"{args.case}#{i + 1}"} for i in range(args.repeat)]
        report["collection"] = await collection_suite(chat, ckpt, saved, probe_confirmation=False)
        report["usage_by_suite"] = CountingGateway.usage
        report["privacy"] = privacy_suite()
        report["duration_s"] = round(time.perf_counter() - t0, 2)
        await chat.aclose()
        await gw.aclose()
        return report
    CountingGateway.suite = "collection"
    report["collection"] = await collection_suite(chat, ckpt, saved)
    CountingGateway.suite = "retrieval"
    report["retrieval"] = (
        (await retrieval_suite(app, gw, args.real_kb, ckpt))
        if args.real_kb
        else {"skipped": "needs --real-kb"}
    )
    CountingGateway.suite = "qa"
    report["qa"] = await qa_suite(chat, args.real_kb, ckpt, saved)
    report["privacy"] = privacy_suite()
    report["usage_by_suite"] = CountingGateway.usage
    if not args.live:
        blob = "\n".join(captured).lower()
        canaries = [
            "dana",
            "rosenfeld",
            "000000018",
            "012345678",
            "עידו",
            "פרלמוטר",
            "omer",
            "katz",
            "000000001",
        ]
        # whole-token match (optional Hebrew prefix letters), so public KB words that merely contain a canary as a
        # substring (e.g. "לעידוד") are not counted as leaks
        report["privacy"]["provider_payload_canary_leaks"] = sum(
            1
            for c in canaries
            if re.search(r"(?<![\w])[והבלמשכ]{0,2}" + re.escape(c.lower()) + r"(?![\w])", blob)
        )
        report["privacy"]["provider_calls_captured"] = len(captured)
    report["duration_s"] = round(time.perf_counter() - t0, 2)
    await chat.aclose()
    await gw.aclose()
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--real-kb", action="store_true")
    ap.add_argument("--index-dir", default="", help="explicit index directory (e.g. knowledge/index_live)")
    ap.add_argument("--case", default="", help="only this collection case (focused re-test)")
    ap.add_argument("--repeat", type=int, default=1, help="repetitions of --case")
    ap.add_argument("--suite", choices=["all", "context", "manual"], default="all")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds between turns (live rate limits)")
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
    name = f"chat_{report['mode']}_{'realkb' if a.real_kb else 'synkb'}" + (
        f"_{a.case}_x{a.repeat}" if a.case else ""
    )
    if a.suite == "context":
        name = f"chat_context_{report['mode']}"
    if a.suite == "manual":
        name = f"chat_manual_{report['mode']}" + (f"_{a.case}_x{a.repeat}" if a.case else "")
    (out / f"{name}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.suite == "manual":
        c = report["manual"]
        print(
            f"{name}: passed {c['passed']}/{c['executed']} (defined {c['defined']}) by_kind={c['by_kind']} "
            f"dup_names={c['names_duplicated']} changed={c['fields_reverted_or_unexpectedly_changed']} "
            f"jargon={c['replies_with_internal_jargon']} narration={c['replies_narrating_internal_steps']} "
            f"payload_leaks={c['gateway_payload_canary_leaks']}/{c['gateway_requests_scanned']} "
            f"usage={report['usage_by_suite']}"
        )
        for r in c["cases"]:
            print(
                f"  {'PASS' if r['passed'] else 'FAIL'} {r['case']} wrong={r['wrong_or_missing_fields']} "
                f"changed={r['unexpectedly_changed_fields']} checks={r['checks']} err={r['error']}"
            )
        return
    if a.suite == "context":
        c = report["context"]
        print(
            f"{name}: passed {c['passed']}/{c['executed']} (defined {c['defined']}) by_kind={c['by_kind']} "
            f"reverted={c['fields_reverted_or_unexpectedly_changed']} jargon={c['replies_with_internal_jargon']} "
            f"usage={report['usage_by_suite']}"
        )
        return
    c, p = report["collection"], report["privacy"]
    report.setdefault("retrieval", {})
    print(
        f"{name}: collection field_acc={c['field_accuracy']} review={c['review_reached_rate']} "
        f"explicit_confirm={c['explicit_confirmation_enforced']} | retrieval={report['retrieval'].get('hit@1')}"
        f"/{report['retrieval'].get('hit@4')} wrong_scope={report['retrieval'].get('wrong_hmo_or_tier_results')} "
        f"oos={report['retrieval'].get('out_of_scope_no_evidence_rate')} | privacy recall={p['span_recall']} "
        f"leaks={p.get('provider_payload_canary_leaks')}"
    )


if __name__ == "__main__":
    main()
