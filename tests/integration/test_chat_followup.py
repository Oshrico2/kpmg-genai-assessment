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


# ------------------------------------------------------------------------------- KB-grounded query expansion
# Live (ADA-002) finding: the short Hebrew name "טיפולי שורש" embeds near alternative-medicine "treatments" (root-canal
# record rank 13-21 for every Hebrew phrasing); with the KB's own bilingual label it ranks 1st.
def test_every_kb_service_name_expands_to_exactly_its_own_label(synthetic_index):
    from services.chat.app.rag import load_index

    idx = load_index(synthetic_index)
    services = {(r["service"], r.get("service_en", "")) for r in idx.records if r["kind"] == "benefit"}
    assert len(services) == 36
    for he, en in services:
        for q in (he, en):
            labels = [label for p, label in idx.service_lexicon if p.search(q)]
            assert labels == [label for _, label in idx.service_lexicon if label.startswith(he + " (")], q


@pytest.mark.parametrize(
    ("query", "service"),
    [
        ("טיפולי שורש?", "טיפולי שורש"),
        ("ומה עם טיפול שורש?", "טיפולי שורש"),
        ("ובטיפולי שורש כמה הנחה?", "טיפולי שורש"),
        ("and root canals?", "טיפולי שורש"),
        ("what about glasses?", "משקפי ראייה"),
        ("do I get braces?", "יישור שיניים"),
        ("ומה לגבי שיאצו?", "שיאצו"),
    ],
)
def test_named_service_is_expanded(synthetic_index, query, service):
    from services.chat.app.rag import load_index

    out = load_index(synthetic_index).expand_query(query)
    assert out.startswith(query + " | " + service + " (")


@pytest.mark.parametrize(
    "query",
    ["ומה לגבי מזג האוויר מחר?", "האם חיסון שפעת כלול במסלול שלי?", "כמה הנחה מגיעה לי?", "ומה במסלול זהב?"],
)
def test_off_topic_and_plan_questions_are_not_expanded(synthetic_index, query):
    from services.chat.app.rag import load_index

    assert load_index(synthetic_index).expand_query(query) == query


async def test_embedding_input_carries_the_kb_label(chat_app_client, capture):
    app, client = chat_app_client
    _, b1 = await turn(client, _qa_state(app), "כמה הנחה יש על סתימות?", locale="he")
    capture.calls.clear()
    await turn(client, b1["state"], "ומה לגבי טיפולי שורש?", locale="he")
    embeds = [kw for op, kw in capture.calls if op == "embeddings"]
    assert embeds[0]["input"][0].startswith("טיפולי שורש? | טיפולי שורש (Root canal treatment)")


# ------------------------------------------------------------------------------- category completion (broad questions)
def _sources_sent_to_model(capture) -> list[dict]:
    """The CONTEXT_JSON sources of the last Q&A chat request, exactly as the provider received them."""
    chats = [kw for op, kw in capture.calls if op != "embeddings"]
    ctx = next(
        m["content"]
        for m in chats[-1]["messages"]
        if m["role"] == "system" and str(m["content"]).startswith("CONTEXT_JSON:")
    )
    return json.loads(ctx[len("CONTEXT_JSON:") :])["sources"]


@pytest.mark.parametrize(
    ("question", "locale"),
    [("אילו הטבות יש לי במרפאות שיניים?", "he"), ("Which dental benefits do I have?", "en")],
)
async def test_broad_question_gets_every_service_of_the_category_for_the_users_plan(
    chat_app_client, capture, synthetic_index, question, locale
):
    from services.chat.app.rag import load_index

    app, client = chat_app_client
    code, body = await turn(client, _qa_state(app), question, locale=locale)
    assert code == 200, body
    sent = _sources_sent_to_model(capture)
    idx = load_index(synthetic_index)
    dental = {
        r["id"]
        for r in idx.records
        if r["kind"] == "benefit"
        and r["file"] == "dentel_services.html"
        and (r["hmo"], r["tier"]) == ("maccabi", "silver")
    }
    assert len(dental) == 6 and dental <= {
        s["id"] for s in sent
    }  # the top-4 cut-off no longer hides services
    # the deterministic plan filter still holds for every added record
    assert all(idx.by_id[s["id"]]["hmo"] in ("maccabi", None) for s in sent)
    assert all(idx.by_id[s["id"]]["tier"] in ("silver", None) for s in sent)


async def test_category_completion_never_lends_evidence_to_an_off_topic_question(chat_app_client, capture):
    app, client = chat_app_client
    _, body = await turn(client, _qa_state(app), "מה מזג האוויר מחר בתל אביב?", locale="he")
    assert body["sources"] == []
    assert _sources_sent_to_model(capture) == []


async def test_category_completion_can_be_switched_off(chat_settings, gateway_client, capture):
    off = chat_settings.model_copy(update={"rag_expand_category": False})
    app = chat_app(off, gateway=gateway_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://chat") as client:
        await turn(client, _qa_state(app), "Which dental benefits do I have?", locale="en")
    assert len(_sources_sent_to_model(capture)) <= off.rag_top_k + 2


def test_qa_prompt_covers_broad_questions_and_other_plans():
    from services.chat.app.orchestrator import QA_PROMPT_VERSION, _prompt

    text = _prompt(QA_PROMPT_VERSION)
    assert "List each service" in text and "names the user's HMO and tier" in text
    assert "Never state, compare" in text


@pytest.mark.parametrize(("model", "expected"), [("mini", "mini"), ("full", "full")])
async def test_collection_model_is_configurable(chat_settings, gateway_client, capture, model, expected):
    s = chat_settings.model_copy(update={"collect_model": model})
    app = chat_app(s, gateway=gateway_client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://chat") as client:
        code, body = await turn(client, {}, "Hi, I'm Dana Rosenfeld, female, 34")
    assert code == 200, body
    models = {kw.get("model") for op, kw in capture.calls if op != "embeddings"}
    assert len(models) == 1 and expected in next(iter(models))


def test_grounding_check_ignores_list_ordinals_but_not_invented_numbers():
    from services.chat.app.orchestrator import ChatOrchestrator

    allowed = {
        "a": Hit({"id": "a", "text": "סתימות: 50% הנחה"}, 0.9),
        "b": Hit({"id": "b", "text": "טיפולי שורש: 40% הנחה, אחריות ל-3 שנים"}, 0.9),
    }
    numbered = "1. סתימות: 50% הנחה\n2) טיפולי שורש: 40% הנחה, אחריות ל-3 שנים"
    check = ChatOrchestrator._answer_problems
    assert check("answer", numbered, ["a", "b"], allowed, "he") == []
    assert check("answer", "1. סתימות: 60% הנחה", ["a"], allowed, "he") == [
        "number"
    ]  # 60 is in no cited source
    assert check("answer", "סתימות: 50% הנחה, עד 7 טיפולים", ["a"], allowed, "he") == ["number"]


def test_production_defaults_for_collection_model_and_id_rule():
    from services.chat.app.config import ChatSettings

    s = ChatSettings(_env_file=None)
    assert s.collect_model == "full" and s.strict_id_checksum is False and s.rag_expand_category is True
