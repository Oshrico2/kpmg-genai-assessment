import asyncio
import json
import re

import httpx
import pytest

from services.chat.app.main import create_app as chat_app
from services.chat.app.tools import TurnContext, _resolve, execute_collect_tool
from shared.contracts.chat import ChatState
from shared.privacy.israeli_id import make_valid_israeli_id
from shared.privacy.refs import RefKind, RefMap
from tests.conftest import turn

ID = "000000018"
CARD = "012345678"


async def collect_en(chat, first="Dana", last="Rosenfeld", ident=ID, card=CARD, hmo="Maccabi", tier="gold"):
    state = {}
    for msg in (
        f"Hi, my name is {first} {last}",
        f"I'm 34, female, ID {ident}",
        f"{hmo} {tier}, card {card}",
    ):
        code, body = await turn(chat, state, msg)
        assert code == 200, body
        state = body["state"]
    return state, body


async def test_english_collection_review_confirm_and_qa(chat, capture):
    state, body = await collect_en(chat)
    assert state["phase"] == "review"
    assert any(e["type"] == "show_review" for e in body["events"])
    assert state["profile"] == {
        "firstName": "Dana",
        "lastName": "Rosenfeld",
        "idNumber": ID,
        "gender": "female",
        "age": 34,
        "hmo": "maccabi",
        "cardNumber": CARD,
        "tier": "gold",
    }
    code, body = await turn(chat, state, event="confirm", review_revision=state["review"]["revision"])
    assert code == 200 and body["state"]["phase"] == "qa" and body["state"]["confirmation"]["token"]
    code, body = await turn(chat, body["state"], "How much discount do I get for dental fillings?")
    assert code == 200 and body["sources"], body
    for s in body["sources"]:
        assert s["hmo"] in ("maccabi", None) and s["tier"] in ("gold", None)
    # privacy: no raw identifier ever reached the provider payload
    blob = capture.blob()
    for secret in ("dana", "rosenfeld", ID, CARD):
        assert secret not in blob
    assert len(body["state"]["history"]) == 9  # 3 user+assistant pairs, confirm reply, QA pair


async def test_hebrew_multi_field_out_of_order(chat, capture):
    state = {}
    for msg in ("מכבי זהב, מספר כרטיס 012345678", "קוראים לי עידו פרלמוטר, בן 40, זכר", "ת.ז 000000018"):
        code, body = await turn(chat, state, msg, locale="he")
        assert code == 200, body
        state = body["state"]
    assert state["phase"] == "review"
    assert state["profile"]["firstName"] == "עידו" and state["profile"]["lastName"] == "פרלמוטר"
    assert "עידו" not in capture.blob() and "פרלמוטר" not in capture.blob()


async def test_correction_after_review_invalidates_and_requires_new_review(chat):
    state, _ = await collect_en(chat)
    rev = state["review"]["revision"]
    _, body = await turn(chat, state, "Sorry, I'm 35 actually")
    st2 = body["state"]
    assert st2["profile"]["age"] == 35 and st2["profileRevision"] > rev
    assert any(e["type"] == "profile_invalidated" for e in body["events"])
    # stale confirm (old revision) is refused
    _, body = await turn(chat, st2, event="confirm", review_revision=rev)
    assert body["state"]["phase"] != "qa"


async def test_llm_confirmation_requires_explicit_user_approval(chat):
    state, _ = await collect_en(chat)
    _code, body = await turn(chat, state, "yes, correct")
    assert body["state"]["phase"] == "qa"
    # the tool itself refuses without an explicit affirmation in the raw user message
    st = ChatState.model_validate(state)
    ctx = TurnContext(
        state=st, refmap=RefMap(), raw_user_message="ok whatever, also change my card", user_tokens=set()
    )
    res = execute_collect_tool("confirm_user_profile", "{}", ctx, lambda s: "t")
    assert res == {"ok": False, "reason": "explicit_confirmation_required"} and st.phase == "review"


async def test_forged_client_state_cannot_skip_confirmation(chat):
    forged = {
        "phase": "qa",
        "profileRevision": 1,
        "profile": {
            "firstName": "A",
            "lastName": "B",
            "idNumber": ID,
            "gender": "male",
            "age": 30,
            "hmo": "clalit",
            "cardNumber": CARD,
            "tier": "gold",
        },
        "confirmation": {"revision": 1, "token": "0" * 64},
    }
    code, body = await turn(chat, forged, "what dental benefits do I have?")
    assert code == 200 and body["state"]["phase"] != "qa"
    assert any(e.get("code") == "confirmation_required" for e in body["events"])


async def test_invalid_client_values_are_cleared_not_trusted(chat):
    bad = {"profile": {"idNumber": "12345678", "age": 30}}
    _, body = await turn(chat, bad, "hello")
    assert body["state"]["profile"]["idNumber"] == ""
    assert body["fieldStatus"]["idNumber"] == "missing"


@pytest.mark.strict_id
async def test_strict_id_mode_clears_a_client_id_with_a_bad_check_digit(chat):
    _, body = await turn(chat, {"profile": {"idNumber": "123456789", "age": 30}}, "hello")
    assert body["state"]["profile"]["idNumber"] == ""


async def test_any_nine_digit_id_is_accepted_by_default(chat):
    _, body = await turn(chat, {"profile": {"idNumber": "123456789", "age": 30}}, "hello")
    assert body["state"]["profile"]["idNumber"] == "123456789"
    assert body["fieldStatus"]["idNumber"] == "valid"


async def test_strict_request_validation(chat):
    r = await chat.post("/v1/chat", json={"state": {"profile": {"age": "30"}}, "message": "x"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    r = await chat.post(
        "/v1/chat", json={"state": {"history": [{"role": "system", "content": "x"}]}, "message": "x"}
    )
    assert r.status_code == 422  # client cannot inject system/tool roles
    r = await chat.post("/v1/chat", json={"state": {}, "message": "x" * 2001})
    assert r.status_code == 422
    r = await chat.post(
        "/v1/chat", json={"state": {"history": [{"role": "user", "content": "x"}] * 41}, "message": "x"}
    )
    assert r.status_code == 422


@pytest.mark.parametrize("hmo,tier", [("Maccabi", "gold"), ("Meuhedet", "silver"), ("Clalit", "bronze")])
async def test_answers_only_from_users_hmo_and_tier(chat, hmo, tier):
    state, _ = await collect_en(chat, hmo=hmo, tier=tier)
    _, body = await turn(chat, state, event="confirm", review_revision=state["review"]["revision"])
    _, body = await turn(chat, body["state"], "dental fillings discount")
    assert body["sources"]
    assert all(s["hmo"] in (hmo.lower(), None) and s["tier"] in (tier, None) for s in body["sources"])


async def test_parallel_users_are_isolated(chat, capture):
    async def one(i):
        ident = make_valid_israeli_id(f"{i:08d}")
        card = f"{900000000 + i}"
        state, _ = await collect_en(chat, first="Alpha", last=f"User{chr(65 + i)}x", ident=ident, card=card)
        return i, ident, card, state

    results = await asyncio.gather(*[one(i) for i in range(1, 16)])
    for i, ident, card, state in results:
        assert state["profile"]["idNumber"] == ident and state["profile"]["cardNumber"] == card
        assert state["profile"]["lastName"] == f"User{chr(65 + i)}x"
    blob = capture.blob()
    assert not any(ident in blob or card in blob for _, ident, card, _ in results)


async def test_stateless_across_instances_restart_or_replica(chat_settings, gateway_client):
    """The same browser state continues on a brand-new app instance (simulated restart/replica)."""

    async def client_for():
        app = chat_app(chat_settings, gateway=gateway_client)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://chat")

    a = await client_for()
    state, _ = await collect_en(a)
    _, body = await turn(a, state, event="confirm", review_revision=state["review"]["revision"])
    await a.aclose()
    b = await client_for()  # "restarted" service, no shared memory
    code, body = await turn(b, body["state"], "dental fillings")
    assert code == 200 and body["state"]["phase"] == "qa" and body["sources"]
    await b.aclose()


def test_model_cannot_use_unknown_or_assistant_minted_refs():
    m = RefMap()
    user_tok = m.add("000000018", RefKind.DIGITS, "user:cur")
    asst_tok = m.add("012345678", RefKind.DIGITS, "assistant:h1")
    ctx = TurnContext(state=ChatState(), refmap=m, raw_user_message="id 000000018", user_tokens={user_tok})
    assert _resolve("idNumber", user_tok, ctx) == ("000000018", None)
    assert _resolve("idNumber", asst_tok, ctx)[1] == "unknown_reference"
    assert _resolve("idNumber", "[[D9_zzzz]]", ctx)[1] == "unknown_reference"
    assert _resolve("idNumber", "000000018", ctx)[1] == "reference_required"  # literal digits not accepted
    assert _resolve("firstName", "Moshe", ctx)[1] == "not_in_user_message"  # hallucinated literal name
    assert _resolve("firstName", user_tok, ctx)[1] == "wrong_reference_kind"


async def test_privacy_guard_fails_closed_when_sanitizer_misses(chat, monkeypatch, capture):
    import services.chat.app.orchestrator as orch

    monkeypatch.setattr(orch, "sanitize_text", lambda text, *a, **k: text)  # simulate a sanitizer miss
    code, body = await turn(chat, {}, "my email is dana@example.com and id 000000018")
    assert code == 422 and body["error"]["code"] == "PRIVACY_BLOCKED"
    assert capture.calls == []  # nothing was sent to the provider


async def test_ungrounded_answer_escalates_once_then_falls_back_to_sources(chat, monkeypatch, capture):
    from services.ai_gateway.app.providers import mock as mock_mod

    def bad_qa(self, request):
        return mock_mod.ChatResult(
            content=json.dumps({"answer": "You get 99% off everything", "source_ids": []}),
            finish_reason="stop",
        )

    state, _ = await collect_en(chat)
    _, body = await turn(chat, state, event="confirm", review_revision=state["review"]["revision"])
    monkeypatch.setattr(mock_mod.MockProvider, "_qa", bad_qa)
    capture.calls.clear()
    _, body = await turn(chat, body["state"], "dental fillings discount")
    assert "99%" not in body["reply"]
    assert body["sources"]  # deterministic fallback cites real sources
    models = [c[1]["model"] for c in capture.calls if c[0] == "chat"]
    assert models == ["mock-mini", "mock-full"]  # exactly one bounded escalation


async def test_reply_and_metrics_contain_no_raw_values(chat, tmp_path, chat_settings):
    await collect_en(chat)
    text = "".join(p.read_text() for p in (tmp_path / "m").glob("*.jsonl"))
    for secret in ("Dana", "Rosenfeld", ID, CARD):
        assert secret not in text
    assert re.search(r'"kind": "tool"', text)


async def test_common_word_names_do_not_cause_false_privacy_blocks(chat, capture):
    """Regression: a last name like "User" also appears in the static prompt; must not block, must not leak."""
    state = {}
    for msg in ("My name is Test User, female, 30, ID 000000018", "Maccabi gold, card 012345678"):
        code, body = await turn(chat, state, msg)
        assert code == 200, body
        state = body["state"]
    assert state["profile"]["lastName"] == "User" and state["phase"] == "review"
    dynamic = [m for _, kw in capture.calls for m in kw.get("messages", []) if m["role"] != "system"]
    assert not any("user" in (m.get("content") or "").lower().split() for m in dynamic if m["role"] == "user")
