"""Regression tests for the intermittent live failure: after an invalid ID, the user's corrected ID was not stored.

A scripted fake model reproduces each failure mode deterministically:
  A) re-uses the OLD (invalid) ID reference  -> tool rejects as stale, model retries with the latest reference
  B) omits the corrected ID                  -> post-turn validation guard gives one bounded extra round
  C) ignores every hint ("stubborn")         -> fails safe: invalid ID never stored, exactly one guard round
"""

from __future__ import annotations

import json
import re

import pytest

from services.ai_gateway.app.providers import mock as mock_mod
from services.ai_gateway.app.providers.base import ChatResult
from services.chat.app.orchestrator import unapplied_labeled_identifiers
from shared.contracts.chat import ChatState
from shared.contracts.gateway import ToolCall
from shared.privacy.refs import RefKind, RefMap
from tests.conftest import turn

TOK = re.compile(r"\[\[D\d+_[a-z0-9]{4}\]\]")
STATE_AFTER_INVALID_ID = {
    "phase": "collect",
    "profile": {
        "firstName": "Omer",
        "lastName": "Katz",
        "gender": "male",
        "hmo": "clalit",
        "tier": "silver",
        "cardNumber": "000000001",
        "idNumber": "",
        "age": None,
    },
    "profileRevision": 3,
    "history": [
        {
            "role": "user",
            "content": "My name is Omer Katz, male, Clalit silver, card 000000001",
            "phase": "collect",
        },
        {"role": "assistant", "content": "Thanks! What is your ID number and age?", "phase": "collect"},
        {"role": "user", "content": "ID 123456789", "phase": "collect"},
        {
            "role": "assistant",
            "content": "That ID number is not valid. Could you check it?",
            "phase": "collect",
        },
    ],
}
CORRECTION = "sorry, age 30 and ID 000000018"


def digit_refs(text: str, n: int) -> list[str]:
    """Refs with n digits according to the inline legend '([[D3_x]]=2 digits, ...)'."""
    return [t for t, d in re.findall(r"(\[\[D\d+_[a-z0-9]{4}\]\])=(\d+) digits", text or "") if int(d) == n]


def call(name: str, args: dict) -> ChatResult:
    return ChatResult(
        content=None,
        tool_calls=[ToolCall(id=f"c{len(json.dumps(args))}", name=name, arguments=json.dumps(args))],
    )


def make_fake(scenario: str):
    def fake_collect(self, request):
        msgs = request.messages
        last = msgs[-1]
        users = [m for m in msgs if m.role == "user"]
        current, earlier = users[-1].content, " ".join(m.content or "" for m in users[:-1])
        old_id = digit_refs(earlier, 9)[-1]
        age = digit_refs(current, 2)[0]
        if last.role == "user":
            if scenario == "stale":
                return call("update_user_profile", {"fields": {"idNumber": old_id, "age": age}})
            return call("update_user_profile", {"fields": {"age": age}})
        if last.role == "tool":
            res = json.loads(last.content)
            stale = [i for i in res.get("invalid", []) if i.get("reason") == "stale_invalid_reference"]
            if stale and scenario == "stale":
                return call(
                    "update_user_profile", {"fields": {"idNumber": stale[0]["latest_message_references"][0]}}
                )
            return ChatResult(content="Thanks, noted.")
        if last.role == "system" and "VALIDATION (code)" in (last.content or ""):
            if scenario == "omit":
                return call(
                    "update_user_profile", {"fields": {"idNumber": TOK.search(last.content).group(0)}}
                )
            return ChatResult(content="Thanks, noted.")
        return ChatResult(content="Thanks, noted.")

    return fake_collect


@pytest.mark.strict_id
@pytest.mark.parametrize("scenario", ["stale", "omit"])
async def test_corrected_id_is_stored(chat, capture, monkeypatch, scenario):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", make_fake(scenario))
    code, body = await turn(chat, STATE_AFTER_INVALID_ID, CORRECTION)
    assert code == 200, body
    prof = body["state"]["profile"]
    assert prof["idNumber"] == "000000018" and prof["age"] == 30
    blob = capture.blob()
    assert "000000018" not in blob and "123456789" not in blob  # still nothing raw sent to the model
    models = [c[1]["model"] for c in capture.calls if c[0] == "chat"]
    if scenario == "stale":
        # stale reference = objective reference error -> the retry round is escalated once
        assert "stale_invalid_reference" in blob and "mock-full" in models
    else:
        assert sum("validation (code)" in json.dumps(c[1]).lower() for c in capture.calls) >= 1


async def test_stubborn_model_fails_safe_with_exactly_one_guard_round(chat, capture, monkeypatch):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", make_fake("stubborn"))
    code, body = await turn(chat, STATE_AFTER_INVALID_ID, CORRECTION)
    assert code == 200
    st = body["state"]
    assert st["profile"]["idNumber"] == "" and st["phase"] == "collect"  # invalid ID never stored, no review
    notes = [
        m
        for _, kw in capture.calls
        for m in kw["messages"]
        if "VALIDATION (code)" in (m.get("content") or "")
    ]
    assert len({n["content"] for n in notes}) == 1  # guard fires once per turn, no loop
    assert len([c for c in capture.calls if c[0] == "chat"]) == 3  # update, reply, guard round reply


def _refmap_with(values: dict[str, str]) -> tuple[RefMap, dict[str, str]]:
    m = RefMap()
    return m, {k: m.add(v, RefKind.DIGITS, "user:cur") for k, v in values.items()}


@pytest.mark.strict_id
def test_guard_detects_only_labelled_valid_unstored_identifiers():
    m, t = _refmap_with({"id": "000000018", "bad": "123456789", "card": "012345678", "age": "30"})
    state = ChatState()
    note = unapplied_labeled_identifiers(f"age {t['age']} and ID {t['id']}", m, state)
    assert note and t["id"] in note and "idNumber" in note and "000000018" not in note
    assert unapplied_labeled_identifiers(f"ID {t['bad']}", m, state) is None  # fails checksum -> no note
    assert unapplied_labeled_identifiers(f"ת.ז {t['id']}", m, state) is not None  # Hebrew cue
    card = unapplied_labeled_identifiers(f"my ID card number {t['card']}", m, state)
    assert card and "cardNumber" in card  # nearest cue wins ("card")
    state.profile.idNumber = "000000018"
    assert unapplied_labeled_identifiers(f"ID {t['id']}", m, state) is None  # already stored
    # unlabelled while both ID and card are missing: never assigned by code, but never silently ignored either
    note = unapplied_labeled_identifiers(f"the number {t['id']}", m, ChatState())
    assert (
        "- idNumber or cardNumber:" in note and "\n- idNumber:" not in note and "\n- cardNumber:" not in note
    )


def test_guard_ignores_inline_legend_and_binds_cue_to_nearest_reference():
    """Regression (found by browser E2E): the legend line "(references: [[D4]]=9 digits, ...)" must not be parsed,
    and a "card" cue before the card reference must not be attributed to an earlier ID reference."""
    m, t = _refmap_with({"id": "000000018", "card": "012345678"})
    state = ChatState()
    state.profile.idNumber, state.profile.cardNumber = "000000018", "012345678"
    text = (
        f"ת.ז {t['id']}, מכבי זהב, מספר כרטיס {t['card']}\n"
        f"(references: {t['id']}=9 digits, {t['card']}=9 digits)"
    )
    note = unapplied_labeled_identifiers(text, m, state) or ""
    assert "idNumber" not in note and "cardNumber" not in note  # stored identifiers are never re-flagged
    state2 = ChatState()
    note = unapplied_labeled_identifiers(f"card {t['card']} and ID {t['id']}", m, state2)
    lines = [ln for ln in note.splitlines() if ln.startswith("- ")]
    assert len(lines) == 2
    assert any(t["card"] in ln and "cardNumber" in ln and "idNumber" not in ln for ln in lines)
    assert any(t["id"] in ln and "idNumber" in ln and "cardNumber" not in ln for ln in lines)
