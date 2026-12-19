"""Regression tests for the intermittent live multi-field omission: the model stored only some of the values the user
gave in one message (e.g. only the card from "Clalit silver, card 000000001"), so review was never reached.

The post-turn validation guard (code) detects every explicit, valid, unstored value and gives ONE bounded extra round.
"""

from __future__ import annotations

import json
import re

from services.ai_gateway.app.providers import mock as mock_mod
from services.ai_gateway.app.providers.base import ChatResult
from services.chat.app.orchestrator import unapplied_user_values
from shared.contracts.chat import ChatState
from shared.contracts.gateway import ToolCall
from shared.privacy.refs import RefKind, RefMap
from tests.conftest import turn

BEFORE_LAST_TURN = {
    "phase": "collect",
    "profile": {
        "firstName": "Omer",
        "lastName": "Katz",
        "gender": "male",
        "idNumber": "000000018",
        "age": None,
        "hmo": None,
        "tier": None,
        "cardNumber": "",
    },
    "profileRevision": 4,
    "history": [
        {"role": "user", "content": "My name is Omer Katz, male, ID 000000018", "phase": "collect"},
        {"role": "assistant", "content": "Thanks! Age, HMO, tier and card number?", "phase": "collect"},
    ],
}
LAST = "I'm 30, Clalit silver, card 000000001"


def call(args: dict) -> ChatResult:
    return ChatResult(
        content=None,
        tool_calls=[
            ToolCall(
                id=f"c{len(json.dumps(args))}",
                name="update_user_profile",
                arguments=json.dumps({"fields": args}),
            )
        ],
    )


def make_fake(cooperative: bool):
    """Stores ONLY the card on the user's message (the live failure); then reacts to the validation note."""

    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user":
            card = re.findall(r"(\[\[D\d+_[a-z0-9]{4}\]\])=9 digits", last.content)[0]
            return call({"cardNumber": card})
        if last.role == "system" and "VALIDATION (code)" in (last.content or "") and cooperative:
            fields = dict(re.findall(r"^- (\w+): (\S+)$", last.content, flags=re.M))
            return call(fields)
        if last.role == "tool" and json.loads(last.content).get("complete") and cooperative:
            return ChatResult(
                content=None, tool_calls=[ToolCall(id="rc", name="request_confirmation", arguments="{}")]
            )
        return ChatResult(content="Thanks, noted.")

    return fake


async def test_multi_field_omission_is_recovered(chat, capture, monkeypatch):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", make_fake(cooperative=True))
    code, body = await turn(chat, BEFORE_LAST_TURN, LAST)
    assert code == 200, body
    p = body["state"]["profile"]
    assert (p["age"], p["hmo"], p["tier"], p["cardNumber"]) == (30, "clalit", "silver", "000000001")
    assert body["state"]["phase"] == "review"  # missing-field recovery -> review reached
    note = next(
        m["content"]
        for _, kw in capture.calls
        for m in kw["messages"]
        if "VALIDATION (code)" in (m.get("content") or "")
    )
    assert "- hmo: clalit" in note and "- tier: silver" in note and "- age: [[D" in note
    assert "cardNumber" not in note  # already stored -> not repeated
    assert "000000001" not in capture.blob()


async def test_stubborn_model_fails_safe_after_one_guard_round(chat, capture, monkeypatch):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", make_fake(cooperative=False))
    _, body = await turn(chat, BEFORE_LAST_TURN, LAST)
    st = body["state"]
    assert (
        st["profile"]["hmo"] is None and st["phase"] == "collect"
    )  # incomplete -> no review, user is asked again
    assert (
        sum(
            "VALIDATION (code)" in (m.get("content") or "")
            for _, kw in capture.calls[-1:]
            for m in kw["messages"]
        )
        == 1
    )


async def test_correction_during_review_is_applied_and_invalidates_review(chat, monkeypatch):
    state = {
        **BEFORE_LAST_TURN,
        "phase": "review",
        "review": {"revision": 4},
        "profile": {
            **BEFORE_LAST_TURN["profile"],
            "age": 34,
            "hmo": "clalit",
            "tier": "silver",
            "cardNumber": "000000001",
        },
    }
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", make_fake(cooperative=True))

    def fake(self, request):  # ignores the correction at first; applies it after the validation note
        last = request.messages[-1]
        if last.role == "system" and "VALIDATION (code)" in (last.content or ""):
            return call(dict(re.findall(r"^- (\w+): (\S+)$", last.content, flags=re.M)))
        return ChatResult(content="Anything else?")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    _, body = await turn(chat, state, "sorry, I'm 35 years old")
    st = body["state"]
    assert st["profile"]["age"] == 35 and st["profileRevision"] > 4
    # old review invalidated; the refreshed summary (new revision) is shown again for explicit confirmation
    assert st["phase"] == "review" and st["review"]["revision"] == st["profileRevision"]
    assert st["confirmation"] is None
    types = [e["type"] for e in body["events"]]
    assert "profile_invalidated" in types and types[-1] == "show_review"


def _ctx(text_values: dict[str, str]) -> tuple[RefMap, dict[str, str]]:
    m = RefMap()
    return m, {k: m.add(v, RefKind.DIGITS, "user:cur") for k, v in text_values.items()}


def lines(note: str | None) -> set[str]:
    return {ln for ln in (note or "").splitlines() if ln.startswith("- ")}


def test_detection_rules():
    m, t = _ctx({"age": "34", "big": "4000"})
    s = ChatState()
    assert lines(unapplied_user_values("not maccabi, clalit gold", m, s)) == {"- hmo: clalit", "- tier: gold"}
    assert "hmo" not in str(
        lines(unapplied_user_values("maccabi or clalit?", m, s))
    )  # conflict -> model decides
    assert lines(unapplied_user_values("אין לי כסף", m, s)) == set()  # "money", not a tier
    assert lines(unapplied_user_values("אני במכבי זהב", m, s)) == {"- hmo: maccabi", "- tier: gold"}
    assert lines(unapplied_user_values(f"אני בת {t['age']}, אישה", m, s)) == {
        f"- age: {t['age']}",
        "- gender: female",
    }
    # a bare 1-3 digit number can only be the age (the only such field) when the message is made of values only ...
    assert lines(unapplied_user_values(f"the number {t['age']}", m, s)) == {f"- age: {t['age']}"}
    # ... but not inside other content, and not outside collection
    assert lines(unapplied_user_values(f"I have {t['age']} cousins", m, s)) == set()
    assert lines(unapplied_user_values(f"the number {t['age']}", m, ChatState(phase="review"))) == set()
    assert lines(unapplied_user_values(f"age {t['big']}", m, s)) == set()  # not a valid age
    assert lines(unapplied_user_values("I'm not female", m, s)) == set()  # negated
    s.profile.hmo = "clalit"
    assert lines(unapplied_user_values("clalit", m, s)) == set()  # already stored
    assert unapplied_user_values("hello there", m, s) is None
