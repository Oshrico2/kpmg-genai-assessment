"""Chat evals: profile collection, retrieval, grounded Q&A and privacy (canary leakage + detector recall).

    python -m evals.runners.chat_eval                    # offline mock (synthetic KB unless --real-kb)
    python -m evals.runners.chat_eval --real-kb          # uses the local supplied HTML index (knowledge/index)
    python -m evals.runners.chat_eval --live --confirm-live --real-kb   # BILLED, needs approval + live index
    python -m evals.runners.chat_eval --suite context    # conversation-context scenarios only (mock dry run)
    python -m evals.runners.chat_eval --suite context --live --confirm-live   # BILLED (~3 calls per turn)
    python -m evals.runners.chat_eval --suite manual     # round-8 manual-testing scenarios (mock dry run)
    python -m evals.runners.chat_eval --suite manual --live --confirm-live    # BILLED (12 cases, 16 turns)
    python -m evals.runners.chat_eval --suite followup --real-kb   # follow-up / ambiguous Q&A (HE+EN), mock
    python -m evals.runners.chat_eval --suite followup --live --confirm-live --index-dir knowledge/index_live
                                                         # BILLED (~13 retrieval + ~60 end-to-end calls)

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
from evals.fixtures.chat_followup_cases import CASES as FOLLOWUP_CASES
from evals.fixtures.chat_manual_cases import CANARIES as MANUAL_CANARIES
from evals.fixtures.chat_manual_cases import CASES as MANUAL_CASES
from evals.fixtures.chat_manual_cases import score as manual_score
from knowledge.build_index import build
from services.chat.app.config import ChatSettings
from services.chat.app.main import create_app as chat_app
from shared.contracts.errors import ServiceError
from shared.gateway_client import GatewayClient
from shared.privacy.refs import TOKEN_RE, RefMap
from shared.privacy.text_sanitizer import QA_POLICY, sanitize_text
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
    ("שמי נועם לוי ואני חבר בכללית", ["נועם", "לוי"]),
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


FOLLOWUP_PROFILE = {
    "firstName": "Dana",
    "lastName": "Rosenfeld",
    "idNumber": "000000018",
    "gender": "female",
    "age": 41,
    "cardNumber": "012345678",
}


def _wrong_scope(hits, hmo: str, tier: str) -> int:
    return sum(1 for h in hits if h.record["hmo"] not in (hmo, None) or h.record["tier"] not in (tier, None))


def _legacy_query(question: str, previous: str) -> str:
    """The pre-round-9 retrieval query: previous question prepended to any question under 6 words."""
    q = TOKEN_RE.sub(" ", question)
    return (TOKEN_RE.sub(" ", previous) + " " + q) if previous and len(q.split()) < 6 else q


PRIOR_ANSWER = {
    "he": "זה מה שמופיע בבסיס הידע עבור המסלול שלך.",
    "en": "Here is what the knowledge base says for your plan.",
}


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)?", text or ""))


async def followup_suite(
    chat, app, gw, ckpt: Checkpoint, pause_s: float = 0.0, answer_cases: set[str] | None = None
) -> dict:
    """Follow-up / paraphrase / ambiguous / topic-change / out-of-scope questions (HE+EN).

    A. Retrieval ablation on the same index and HMO/tier filter: legacy single query vs context-aware queries (all
       queries of all cases in 1-2 batched embedding requests): expected-record hit and rank, isolation.
    B. End-to-end answer for the LAST turn through the stateless API (confirmed QA state; earlier turns given as
       history with a neutral prior answer, so only the evaluated turn is billed): citation accuracy, the expected
       record's number in the answer, cited-source isolation."""
    from services.chat.app.orchestrator import merge_hits, rewrite_queries
    from shared.contracts.chat import ChatState
    from shared.contracts.gateway import EmbeddingPurpose, EmbeddingRequest
    from shared.privacy.vocabulary import get_vocabulary

    orch = app.state.orchestrator
    index, s = orch.index, orch.s
    vocab = get_vocabulary(15_000, orch.kb_terms)

    # ---- A. retrieval ablation (batched) ----
    CountingGateway.suite = "followup_retrieval"
    plans, inputs = [], []
    for case in FOLLOWUP_CASES:
        rm = RefMap()
        turns = [sanitize_text(t, rm, vocab, policy=QA_POLICY, provenance="user:h") for t in case["turns"]]
        prev, cur = (turns[-2] if len(turns) > 1 else ""), turns[-1]
        rewritten = rewrite_queries(cur, prev, orch.kb_terms)
        # [legacy, rewrite-only..., rewrite + KB expansion... (what _retrieve embeds)]
        qs = [_legacy_query(cur, prev), *rewritten, *[index.expand_query(q) for q in rewritten]]
        plans.append((case, len(inputs), len(rewritten)))
        inputs.extend(qs)
    vectors, mode = [], "mock"
    for k in range(0, len(inputs), 64):
        emb = await gw.embed(EmbeddingRequest(purpose=EmbeddingPurpose.QUERY, inputs=inputs[k : k + 64]))
        vectors.extend(emb.vectors)
        mode = emb.mode
    if mode != index.mode:
        raise SystemExit(f"index is {index.mode} but the Gateway embeds in {mode} mode")
    thr = s.rag_threshold_live if mode == "live" else s.rag_threshold_mock

    # ---- B. end-to-end answers ----
    CountingGateway.suite = "followup_answer"
    rows: list[dict] = []
    ablation_rows: list[dict] = []
    for case, start, n in plans:
        hmo, tier, exp = case["hmo"], case["tier"], case["expect"]
        vecs = vectors[start : start + 1 + 2 * n]
        per = [index.search(v, hmo=hmo, tier=tier, top_k=s.rag_top_k, threshold=thr) for v in vecs]
        legacy_hits = per[0]
        rewrite_only_hits = merge_hits(per[1 : 1 + n], s.rag_top_k)
        new_hits = merge_hits(per[1 + n :], s.rag_top_k)
        deep = [h.record["id"] for h in index.search(vecs[0], hmo=hmo, tier=tier, top_k=400, threshold=-1.0)]
        new_ids = [h.record["id"] for h in new_hits]
        ro_ids = [h.record["id"] for h in rewrite_only_hits]
        legacy_rank = deep.index(exp) + 1 if exp in deep else None
        new_rank = new_ids.index(exp) + 1 if exp in new_ids else None
        rewrite_only_rank = ro_ids.index(exp) + 1 if exp in ro_ids else None
        ablation_rows.append(
            {
                "case": case["id"],
                "kind": case["kind"],
                "ranked": exp is not None,
                "legacy": legacy_rank if exp in [h.record["id"] for h in legacy_hits] else None,
                "rewrite_only": rewrite_only_rank,
                "new": new_rank,
                "rank_legacy_unthresholded": legacy_rank,
                "wrong_scope": _wrong_scope(new_hits, hmo, tier) + _wrong_scope(rewrite_only_hits, hmo, tier),
            }
        )
        if answer_cases is not None and case["id"] not in answer_cases:
            continue  # retrieval measured for every case; the billed answer only for the selected ones

        st = ChatState.model_validate(
            {
                "phase": "qa",
                "profile": {**FOLLOWUP_PROFILE, "hmo": hmo, "tier": tier},
                "profileRevision": 8,
                "history": [
                    item
                    for q in case["turns"][:-1]
                    for item in (
                        {"role": "user", "content": q, "phase": "qa"},
                        {"role": "assistant", "content": PRIOR_ANSWER[case["locale"]], "phase": "qa"},
                    )
                ],
            }
        )
        state = {**json.loads(st.model_dump_json()), "confirmation": {"revision": 8, "token": orch.sign(st)}}
        code, body = await _post(
            chat, {"state": state, "message": case["turns"][-1], "locale": case["locale"]}
        )
        error = None if code == 200 else body["error"]["code"]
        if pause_s:
            await asyncio.sleep(pause_s)
        sources = body.get("sources", []) if not error else []
        cited = [src["id"] for src in sources]
        reply = body.get("reply", "") if not error else ""
        cited_scope_ok = all(
            src.get("hmo") in (hmo, None) and src.get("tier") in (tier, None) for src in sources
        )
        wrong_scope = _wrong_scope(new_hits, hmo, tier)
        number_ok = number_all = None
        clarified = standalone_forbidden = None
        if exp is None and case["kind"] == "out_of_scope":
            # "no borrowed evidence" = no contextual query was added; records the off-topic question retrieves by
            # itself (ADA in/out-of-scope overlap, same for legacy) are reported, and must not be cited
            forbid = case["forbid"]
            e2e_ok = not any(c.startswith(forbid) for c in cited) and error is None
            retrieval_ok = n == 1
            standalone_forbidden = any(i.startswith(forbid) for i in new_ids)
            legacy_ok = not any(h.record["id"].startswith(forbid) for h in legacy_hits)
        elif exp is None:  # ambiguous without context: isolation only; clarification reported (heuristic)
            e2e_ok, retrieval_ok, legacy_ok = error is None, True, True
            clarified = "?" in reply
        else:
            e2e_ok = exp in cited and error is None
            retrieval_ok, legacy_ok = exp in new_ids, exp in [h.record["id"] for h in legacy_hits]
            expected_numbers = _numbers(index.by_id[exp]["benefit"])
            if (
                expected_numbers
            ):  # any number of the expected record (a "how many" answer quotes only the count)
                number_ok = bool(expected_numbers & _numbers(reply))
                number_all = expected_numbers <= _numbers(reply)
        row = {
            "case": case["id"],
            "kind": case["kind"],
            "locale": case["locale"],
            "queries": n,
            "retrieval_ok": retrieval_ok,
            "legacy_retrieval_ok": legacy_ok,
            "expected_rank_legacy": legacy_rank,  # rank for the legacy query (unthresholded, filtered)
            "expected_rank_rewrite_only": rewrite_only_rank,  # context-aware rewrite without KB expansion
            "expected_rank_new": new_rank,  # rewrite + KB expansion: position among the sources given to the model
            "sources": len(new_hits),
            "wrong_scope_results": wrong_scope,
            "cited": len(cited),
            "answer_cites_expected": e2e_ok,
            "cited_precision": (round(1 / len(cited), 3) if exp in cited else 0.0) if exp and cited else None,
            "expected_number_in_answer": number_ok,
            "all_expected_numbers_in_answer": number_all,
            "off_topic_question_retrieved_previous_topic_records": standalone_forbidden,
            "cited_scope_ok": cited_scope_ok,
            "clarifying_question": clarified,
            "error": error,
            "passed": retrieval_ok
            and e2e_ok
            and cited_scope_ok
            and wrong_scope == 0
            and number_ok is not False,
        }
        ckpt.write("followup", row)
        rows.append(row)
        if error == "BUDGET_EXCEEDED":
            break

    def mrr(key: str) -> float:
        ranked = [r for r in rows if r["kind"] not in ("out_of_scope", "ambiguous")]
        return round(sum(1 / r[key] for r in ranked if r[key]) / max(1, len(ranked)), 3)

    by_kind: dict[str, dict] = {}
    for r in rows:
        k = by_kind.setdefault(r["kind"], {"cases": 0, "passed": 0, "legacy_retrieval_ok": 0})
        k["cases"] += 1
        k["passed"] += int(r["passed"])
        k["legacy_retrieval_ok"] += int(r["legacy_retrieval_ok"])
    with_numbers = [r for r in rows if r["expected_number_in_answer"] is not None]
    ranked = [a for a in ablation_rows if a["ranked"]]

    def amrr(key: str) -> float:
        return round(sum(1 / a[key] for a in ranked if a[key]) / max(1, len(ranked)), 3)

    ablation = {
        "ranked_cases": len(ranked),
        "in_sources_legacy": sum(a["legacy"] is not None for a in ranked),
        "in_sources_rewrite_only": sum(a["rewrite_only"] is not None for a in ranked),
        "in_sources_new": sum(a["new"] is not None for a in ranked),
        "first_source_new": sum(a["new"] == 1 for a in ranked),
        "mrr_legacy": amrr("legacy"),
        "mrr_rewrite_only": amrr("rewrite_only"),
        "mrr_new": amrr("new"),
        "wrong_scope_results": sum(a["wrong_scope"] for a in ablation_rows),
        "per_case": ablation_rows,
    }
    return {
        "cases": rows,
        "executed": len(rows),
        "defined": len(FOLLOWUP_CASES),
        "passed": sum(r["passed"] for r in rows),
        "retrieval_ok": sum(r["retrieval_ok"] for r in rows),
        "retrieval_ablation_all_cases": ablation,
        "legacy_retrieval_ok": sum(r["legacy_retrieval_ok"] for r in rows),
        "mrr_expected_legacy": mrr("expected_rank_legacy"),
        "mrr_expected_rewrite_only": mrr("expected_rank_rewrite_only"),
        "mrr_expected_new": mrr("expected_rank_new"),
        "answer_cites_expected": sum(r["answer_cites_expected"] for r in rows),
        "expected_number_in_answer": f"{sum(bool(r['expected_number_in_answer']) for r in with_numbers)}/"
        f"{len(with_numbers)}",
        "all_expected_numbers_in_answer": f"{sum(bool(r['all_expected_numbers_in_answer']) for r in with_numbers)}/"
        f"{len(with_numbers)}",
        "wrong_scope_results": sum(r["wrong_scope_results"] for r in rows),
        "cited_out_of_scope": sum(not r["cited_scope_ok"] for r in rows),
        "embedding_requests_retrieval_ablation": -(-len(inputs) // 64),
        "by_kind": by_kind,
        "note": "out_of_scope: no evidence borrowed from the previous topic; ambiguous: isolation only "
        "(clarifying_question is a heuristic); legacy = previous question prepended to questions under 6 words",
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
    if args.suite == "followup":
        selected = {c.strip() for c in args.case.split(",") if c.strip()} or None
        report["followup"] = await followup_suite(
            chat, app, gw, ckpt, pause_s=args.pause, answer_cases=selected
        )
        u = CountingGateway.usage.get("followup_answer", {})
        n = max(1, report["followup"]["executed"])
        report["followup"]["tokens_per_answered_question"] = {
            "input": round(u.get("input_tokens", 0) / n),
            "output": round(u.get("output_tokens", 0) / n),
            "chat_calls": round(u.get("chat_calls", 0) / n, 2),
            "embedding_calls": round(u.get("embedding_calls", 0) / n, 2),
        }
        report["usage_by_suite"] = CountingGateway.usage
        report["duration_s"] = round(time.perf_counter() - t0, 2)
        await chat.aclose()
        await gw.aclose()
        return report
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
    ap.add_argument("--suite", choices=["all", "context", "manual", "followup"], default="all")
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
    if a.suite == "followup":
        name = f"chat_followup_{report['mode']}_{'realkb' if a.real_kb or a.index_dir else 'synkb'}" + (
            "_retest" if a.case else ""
        )
    if a.suite == "manual":
        name = f"chat_manual_{report['mode']}" + (f"_{a.case}_x{a.repeat}" if a.case else "")
    (out / f"{name}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.suite == "followup":
        c = report["followup"]
        print(
            f"{name}: passed {c['passed']}/{c['executed']} retrieval {c['retrieval_ok']} (legacy "
            f"{c['legacy_retrieval_ok']}) MRR {c['mrr_expected_legacy']}->{c['mrr_expected_rewrite_only']}->"
            f"{c['mrr_expected_new']} ablation_all={ {k: v for k, v in c['retrieval_ablation_all_cases'].items() if k != 'per_case'} } answer_cites "
            f"{c['answer_cites_expected']} numbers {c['expected_number_in_answer']} wrong_scope "
            f"{c['wrong_scope_results']} cited_out_of_scope {c['cited_out_of_scope']} "
            f"per_q={c['tokens_per_answered_question']} usage={report['usage_by_suite']}"
        )
        for r in c["cases"]:
            print(
                f"  {'PASS' if r['passed'] else 'FAIL'} {r['case']} q={r['queries']} ret={r['retrieval_ok']} "
                f"legacy={r['legacy_retrieval_ok']} rank={r['expected_rank_legacy']}->"
                f"{r['expected_rank_rewrite_only']}->{r['expected_rank_new']} "
                f"e2e={r['answer_cites_expected']} num={r['expected_number_in_answer']} cited={r['cited']} "
                f"src={r['sources']} clar={r['clarifying_question']} "
                f"scope={r['wrong_scope_results']} err={r['error']}"
            )
        return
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
