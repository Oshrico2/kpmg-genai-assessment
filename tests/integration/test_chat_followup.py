"""Context-aware retrieval for follow-up / ambiguous Q&A questions (owner's manual RAG finding, Maccabi silver):
"ומה לגבי טיפולי שורש?" answered "not available" while the explicit question returned the 40% discount.

Root cause: any question under 6 words was embedded TOGETHER with the previous question; after a question about
another service, the previous topic dominated the single query and pushed the root-canal record out of the top-K
(mock space: rank 4 at the cut-off; live ADA space is more compressed). Fix: ``rewrite_queries`` + ``merge_hits``.
"""

from __future__ import annotations

import json

import httpx
import pytest

from evals.fixtures.chat_followup_cases import CASES as FOLLOWUP_CASES
from evals.runners.chat_eval import FOLLOWUP_PROFILE, followup_suite
from services.chat.app.main import create_app as chat_app
from services.chat.app.orchestrator import merge_hits, rewrite_queries
from services.chat.app.rag import Hit
from shared.contracts.chat import ChatState
from tests.conftest import turn

KB = frozenset({"טיפולי", "שורש", "סתימות", "root", "canal", "fillings", "acupuncture", "glasses", "ראייה"})


@pytest.mark.parametrize(
    ("question", "previous", "expected"),
    [
        # names its own service: standalone (lead-in stripped) first, then the contextual query
        (
            "ומה לגבי טיפולי שורש?",
            "כמה הנחה יש על סתימות?",
            ["טיפולי שורש?", "כמה הנחה יש על סתימות? טיפולי שורש?"],
        ),
        (
            "and what about root canals?",
            "fillings discount?",
            ["root canals?", "fillings discount? root canals?"],
        ),
        # no topic of its own: the contextual query leads
        (
            "וכמה טיפולים מגיעים לי?",
            "מה ההנחה על דיקור?",
            ["מה ההנחה על דיקור? וכמה טיפולים מגיעים לי?", "וכמה טיפולים מגיעים לי?"],
        ),
        (
            "ומה במסלול זהב?",
            "כמה הנחה יש על סתימות?",
            ["כמה הנחה יש על סתימות? ומה במסלול זהב?", "ומה במסלול זהב?"],
        ),
        # off-topic follow-up: the previous topic never lends evidence
        ("ומה לגבי מזג האוויר מחר?", "כמה הנחה יש על סתימות?", ["מזג האוויר מחר?"]),
        ("and what about the weather tomorrow?", "fillings discount?", ["the weather tomorrow?"]),
        ("האם חיסון שפעת כלול במסלול שלי?", "כמה הנחה יש על סתימות?", ["האם חיסון שפעת כלול במסלול שלי?"]),
        # self-contained long question and first question: single standalone query
        (
            "כמה הנחה יש על טיפולי שורש במכבי כסף ובאיזה תנאים בדיוק?",
            "כמה הנחה יש על סתימות?",
            ["כמה הנחה יש על טיפולי שורש במכבי כסף ובאיזה תנאים בדיוק?"],
        ),
        ("ומה לגבי טיפולי שורש?", "", ["טיפולי שורש?"]),
    ],
)
def test_rewrite_queries(question, previous, expected):
    assert rewrite_queries(question, previous, KB) == expected


def test_rewrite_queries_drop_privacy_references():
    qs = rewrite_queries("[[W1_ab12]] ומה לגבי טיפולי שורש?", "קוראים לי [[W2_ab12]], כמה על סתימות?", KB)
    assert all("[[" not in q for q in qs)


def _hit(rid: str, score: float) -> Hit:
    return Hit({"id": rid}, score)


def test_merge_keeps_primary_hits_first():
    primary = [_hit("p1", 0.80), _hit("p2", 0.79), _hit("p3", 0.78), _hit("p4", 0.77)]
    context = [_hit("c1", 0.95), _hit("c2", 0.94), _hit("p1", 0.93), _hit("c3", 0.90)]
    merged = [h.record["id"] for h in merge_hits([primary, context], top_k=4)]
    assert merged[:3] == ["p1", "p2", "p3"]  # the standalone question's best records always lead
    assert merged[3:] == ["c1", "c2", "c3"] and len(merged) == 6  # context additions, capped at top_k + 2
    assert merge_hits([primary], 4) == primary  # single query: unchanged behavior


@pytest.fixture
async def chat_app_client(chat_settings, gateway_client):
    app = chat_app(chat_settings, gateway=gateway_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://chat") as client:
        yield app, client


class _NoCheckpoint:
    def write(self, *_):
        return None


async def test_followup_suite_mock(chat_app_client, gateway_client):
    """All HE/EN follow-up and ambiguous cases on the synthetic KB through the real mock provider: the expected
    record is retrieved AND cited, nothing outside the user's HMO/tier, off-topic follow-ups get no borrowed evidence."""
    app, client = chat_app_client
    report = await followup_suite(client, app, gateway_client, _NoCheckpoint())
    failed = [r for r in report["cases"] if not r["passed"]]
    assert not failed, failed
    assert report["wrong_scope_results"] == 0 and report["executed"] == len(FOLLOWUP_CASES)


def _qa_state(app, hmo="maccabi", tier="silver") -> dict:
    st = ChatState.model_validate(
        {"phase": "qa", "profile": {**FOLLOWUP_PROFILE, "hmo": hmo, "tier": tier}, "profileRevision": 8}
    )
    return {
        **json.loads(st.model_dump_json()),
        "confirmation": {"revision": 8, "token": app.state.orchestrator.sign(st)},
    }


async def test_follow_up_uses_one_embedding_request_without_pii(chat_app_client, capture):
    app, client = chat_app_client
    state = _qa_state(app)
    _, b1 = await turn(
        client, state, "כמה הנחה יש על סתימות? קוראים לי דנה רוזנפלד, ת.ז 000000018", locale="he"
    )
    capture.calls.clear()
    code, b2 = await turn(client, b1["state"], "ומה לגבי טיפולי שורש?", locale="he")
    assert code == 200, b2
    embeds = [kw for op, kw in capture.calls if op == "embeddings"]
    assert len(embeds) == 1 and len(embeds[0]["input"]) == 2  # standalone + contextual, one billed request
    blob = json.dumps(embeds, ensure_ascii=False)
    assert "000000018" not in blob and "דנה" not in blob and "רוזנפלד" not in blob
    assert "dentel_services:r3:maccabi:silver" in [s["id"] for s in b2["sources"]]
    assert all(s["hmo"] in ("maccabi", None) and s["tier"] in ("silver", None) for s in b2["sources"])


async def test_off_topic_follow_up_gets_no_evidence(chat_app_client, capture):
    app, client = chat_app_client
    _, b1 = await turn(client, _qa_state(app), "כמה הנחה יש על טיפולי שורש?", locale="he")
    capture.calls.clear()
    _, b2 = await turn(client, b1["state"], "ומה לגבי מזג האוויר מחר?", locale="he")
    assert b2["sources"] == []
    embeds = [kw for op, kw in capture.calls if op == "embeddings"]
    assert len(embeds[0]["input"]) == 1  # no contextual query for an off-topic follow-up
