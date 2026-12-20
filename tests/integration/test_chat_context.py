"""Regression tests for conversational context handling (manual-testing findings):

1. single-field corrections during review were not reliably saved;
2. previously corrected fields could revert to superseded / invalid values from older messages;
3. unlabeled answers given in the order of the assistant's questions were not recognized;
4. internal validation feedback leaked to the user ("age (0 digits)").

Mock behavior: the shared scenario set (all 8 fields, Hebrew + English) runs through the real mock provider.
Live behavior: fakes reproduce the failure modes observed with the live model (re-sending stale references, passive
handling of bare answers, wrong-kind references, literal common-word names, forgetting request_confirmation). The same
scenario set runs live via ``python -m evals.runners.chat_eval --suite context`` (billed, owner approval required).
"""

from __future__ import annotations

import json
import re

import pytest

from evals.fixtures.chat_context_cases import CASES, review_state, score
from services.ai_gateway.app.providers import mock as mock_mod
from services.ai_gateway.app.providers.base import ChatResult
from services.chat.app.orchestrator import ChatOrchestrator, pending_fields
from shared.contracts.chat import ChatState
from shared.contracts.gateway import ToolCall
from shared.privacy.refs import RefMap
from shared.privacy.text_sanitizer import COLLECT_POLICY, sanitize_text
from shared.privacy.vocabulary import get_vocabulary
from tests.conftest import turn

LEGEND_RE = re.compile(r"(\[\[D\d+_[a-z0-9]{4}\]\])=(\d+) digits")


async def run_case(chat, case: dict) -> dict:
    state, replies, error = json.loads(json.dumps(case["state"])), [], None
    for msg in case["turns"]:
        code, body = await turn(chat, state, msg, locale=case["locale"])
        if code != 200:
            error = body["error"]["code"]
            break
        state = body["state"]
        replies.append(body["reply"])
    return score(case, state, replies, error)


# ---------------------------------------------------------------------------------------------- mock behavior
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
async def test_context_scenarios_mock(chat, case):
    row = await run_case(chat, case)
    assert row["passed"], row


async def test_review_correction_bumps_revision_and_refreshes_review(chat):
    state = review_state("en")
    code, body = await turn(chat, state, "Actually I'm 42", locale="en")
    assert code == 200
    st = body["state"]
    assert st["profile"]["age"] == 42 and st["profileRevision"] == 7
    assert st["phase"] == "review" and st["review"]["revision"] == 7
    # the stale review button cannot confirm the new revision
    code, body2 = await turn(chat, st, event="confirm", review_revision=6, locale="en")
    assert body2["state"]["phase"] == "review"
    code, body3 = await turn(chat, st, event="confirm", review_revision=7, locale="en")
    assert body3["state"]["phase"] == "qa"


# ---------------------------------------------------------------------------------------------- live-like fakes
def call(fields: dict, cid: str = "c1") -> ChatResult:
    return ChatResult(
        content=None,
        tool_calls=[ToolCall(id=cid, name="update_user_profile", arguments=json.dumps({"fields": fields}))],
    )


def user_refs(request, digits: int) -> list[str]:
    """Digit references with the given length, in conversation order (from the value-free inline legends)."""
    out = []
    for m in request.messages:
        if m.role == "user":
            out += [
                tok for tok, n in LEGEND_RE.findall(m.content or "") if int(n) == digits and tok not in out
            ]
    return out


async def test_stale_history_references_never_overwrite_validated_fields(chat, monkeypatch):
    """The live model re-sent the whole profile with references from older messages (the earlier age 40 and the
    rejected ID) together with the requested change. Only the change may apply; nothing is reported as invalid."""
    seen: list[dict] = []

    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user":
            return call(
                {"hmo": "clalit", "age": user_refs(request, 2)[0], "idNumber": user_refs(request, 9)[0]}
            )
        if last.role == "tool":
            seen.append(json.loads(last.content))
            return (
                ChatResult(
                    content=None, tool_calls=[ToolCall(id="rc", name="request_confirmation", arguments="{}")]
                )
                if len(seen) == 1
                else ChatResult(content="Updated - please review.")
            )
        return ChatResult(content="ok")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    code, body = await turn(chat, review_state("en"), "Sorry, my HMO is Clalit", locale="en")
    assert code == 200, body
    p = body["state"]["profile"]
    assert p["hmo"] == "clalit" and p["age"] == 41 and p["idNumber"] == "000000018"
    assert seen[0]["updated"] == ["hmo"] and sorted(seen[0]["kept"]) == ["age", "idNumber"]
    assert seen[0]["invalid"] == []  # the old invalid ID is not presented as a new validation error
    assert body["state"]["phase"] == "review"


async def test_corrected_value_survives_later_turns(chat, monkeypatch):
    """Turn 1 corrects the age; on turn 2 the model re-sends the superseded age from history: it must stay."""

    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user" and "Clalit" in (last.content or ""):
            return call({"hmo": "clalit", "age": user_refs(request, 2)[0]})  # [0] = the oldest age (40)
        if last.role == "user":
            return call({"age": LEGEND_RE.findall(last.content)[0][0]})
        return ChatResult(content="Done.")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    _, b1 = await turn(chat, review_state("en"), "Actually I'm 42", locale="en")
    assert b1["state"]["profile"]["age"] == 42
    _, b2 = await turn(chat, b1["state"], "Also my HMO is Clalit", locale="en")
    assert b2["state"]["profile"]["age"] == 42 and b2["state"]["profile"]["hmo"] == "clalit"


async def test_correction_in_latest_message_still_wins(chat, monkeypatch):
    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user":
            return call({"idNumber": LEGEND_RE.findall(last.content)[0][0]})
        return ChatResult(content="Updated.")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    _, body = await turn(chat, review_state("en"), "Sorry, my ID number is 000000026", locale="en")
    assert body["state"]["profile"]["idNumber"] == "000000026"


async def test_swap_of_first_and_last_name_is_allowed(chat, monkeypatch):
    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user":
            words = re.findall(r"\[\[W\d+_[a-z0-9]{4}\]\]", request.messages[2].content)  # first user message
            return call({"firstName": words[1], "lastName": words[0]})
        return ChatResult(content="Swapped.")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    _, body = await turn(chat, review_state("en"), "you swapped my first and last name", locale="en")
    p = body["state"]["profile"]
    assert (p["firstName"], p["lastName"]) == ("Rosenfeld", "Dana")


def passive_then_cooperative(self, request):
    """Live failure mode: the model answers without storing bare values; it applies the code note when given one."""
    last = request.messages[-1]
    if last.role == "system" and "VALIDATION (code)" in (last.content or ""):
        return call(dict(re.findall(r"^- (\w+): (.+)$", last.content, flags=re.M)), "c2")
    return ChatResult(content="Thanks!")


@pytest.mark.parametrize(
    "cid",
    [
        "en_unlabeled_id_then_card",
        "en_unlabeled_card_then_id",
        "he_unlabeled_id_then_card",
        "he_unlabeled_age_hmo_tier",
        "en_unlabeled_names",
        "he_unlabeled_names",
        "en_unlabeled_age",
    ],
)
async def test_unlabeled_answers_resolved_by_question_order(chat, monkeypatch, cid):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", passive_then_cooperative)
    case = next(c for c in CASES if c["id"] == cid)
    row = await run_case(chat, case)
    assert row["passed"], row


async def test_genuinely_ambiguous_bare_values_are_left_to_the_model(chat, monkeypatch):
    """Two 9-digit numbers after a question about the ID only: no mapping is forced (the model asks)."""
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", passive_then_cooperative)
    case = next(c for c in CASES if c["id"] == "en_unlabeled_id_then_card")
    state = json.loads(json.dumps(case["state"]))
    state["history"][-1]["content"] = "Thanks! What is your ID number?"
    _, body = await turn(chat, state, "000000018 012345678", locale="en")
    p = body["state"]["profile"]
    assert p["idNumber"] == "" and p["cardNumber"] == ""


async def test_wrong_kind_reference_hint_has_no_digit_count(chat, monkeypatch):
    """ "age (0 digits)": a word reference passed as the age produced reference_digits=0, which the model repeated."""
    seen: list[dict] = []

    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user":
            word = re.findall(r"\[\[W\d+_[a-z0-9]{4}\]\]", last.content)[0]
            return call({"age": word})
        if last.role == "tool":
            seen.append(json.loads(last.content))
        return ChatResult(content="Please send your age (0 digits).")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    state = next(c for c in CASES if c["id"] == "en_unlabeled_age")["state"]
    _, body = await turn(chat, state, "my name is Dana and I'm 41", locale="en")
    item = seen[0]["invalid"][0]
    assert item["field"] == "age" and "reference_digits" not in item and "word" in item["hint"]
    assert "0 digits" not in body["reply"]  # never shown to the user


def test_clean_reply_removes_internal_jargon():
    assert ChatOrchestrator._clean_reply("Please send your age (0 digits).") == "Please send your age."
    assert "checksum_failed" not in ChatOrchestrator._clean_reply(
        "ID rejected: checksum_failed, please retry"
    )


async def test_common_word_name_stored_literally_does_not_block_next_round(chat, monkeypatch):
    """A name that is also an ordinary word is not masked at sentence start ("Rose ..."); once stored literally, the
    next round of the same turn carried it in clear and the egress guard blocked the turn (PRIVACY_BLOCKED)."""
    rounds = {"n": 0}

    def fake(self, request):
        rounds["n"] += 1
        last = request.messages[-1]
        if last.role == "user":
            return call({"firstName": "Rose"})
        return ChatResult(content="Nice to meet you! What is your last name?")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    code, body = await turn(chat, {}, "Rose is my first name", locale="en")
    assert code == 200, body
    assert body["state"]["profile"]["firstName"] == "Rose" and rounds["n"] == 2


async def test_hebrew_common_word_name_no_privacy_block(chat):
    """ "גיל" is a first name and the word for "age" (it appears in the assistant's own questions)."""
    state = {
        "history": [
            {"role": "user", "content": "שלום", "phase": "collect"},
            {"role": "assistant", "content": "אפשר בבקשה את שם פרטי, שם משפחה, גיל?", "phase": "collect"},
        ]
    }
    code, body = await turn(chat, state, "קוראים לי גיל ברזילי", locale="he")
    assert code == 200, body
    assert body["state"]["profile"]["firstName"] == "גיל"


async def test_review_refreshed_when_model_forgets_request_confirmation(chat, monkeypatch):
    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user":
            return call({"tier": "silver"})
        return ChatResult(content="Updated your tier.")  # no request_confirmation

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    _, body = await turn(chat, review_state("en"), "My tier is actually silver", locale="en")
    st = body["state"]
    assert st["profile"]["tier"] == "silver"
    assert st["phase"] == "review" and st["review"]["revision"] == st["profileRevision"]
    assert body["events"][-1]["type"] == "show_review"


# ---------------------------------------------------------------------------------------------- units
def _state(history_assistant: str, phase: str = "collect", **profile) -> ChatState:
    return ChatState.model_validate(
        {
            "phase": phase,
            "profile": profile,
            "history": [
                {"role": "user", "content": "hi", "phase": phase},
                {"role": "assistant", "content": history_assistant, "phase": phase},
            ],
        }
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("What are your ID number and HMO card number?", ["idNumber", "cardNumber"]),
        ("What are your HMO card number and your ID number?", ["cardNumber", "idNumber"]),
        ("מה מספר תעודת הזהות שלך ומה מספר כרטיס הקופה?", ["idNumber", "cardNumber"]),
        ("תודה! בן כמה אתה, ובאיזו קופת חולים ומסלול?", ["age", "hmo", "tier"]),
        ("What is your first name and last name?", ["firstName", "lastName"]),
        ("מה השם הפרטי ושם המשפחה שלך?", ["firstName", "lastName"]),
        ("What's your full name?", ["firstName", "lastName"]),
        ("I saved your ID. How old are you?", ["age"]),  # statements do not count when there is a question
        (
            "Could you please tell me your gender, age, HMO (Maccabi / Meuhedet / Clalit)?",
            ["gender", "age", "hmo"],
        ),
        ("אפשר בבקשה את מין, גיל, קופת חולים (מכבי / מאוחדת / כללית)?", ["gender", "age", "hmo"]),
        ("Please share your membership tier (Gold / Silver / Bronze).", ["tier"]),
        ("Thanks, all set.", []),
    ],
)
def test_pending_fields(text, expected):
    assert pending_fields(_state(text)) == expected


def test_pending_fields_skip_valid_in_collect_but_keep_in_review():
    assert pending_fields(_state("What are your ID and age?", idNumber="000000018")) == ["age"]
    st = _state("What is your correct age?", phase="review", age=41)
    assert pending_fields(st) == ["age"]


def test_sanitizer_keeps_separate_answers_separate():
    vocab = get_vocabulary(8_000)

    def refs(text):
        m = RefMap()
        sanitize_text(text, m, vocab, policy=COLLECT_POLICY, provenance="user:cur")
        return [e.original for e in m.entries()]

    assert refs("000000018 012345678") == ["000000018", "012345678"]
    assert refs("41 000000018") == ["41", "000000018"]
    assert refs("000 000 018") == ["000 000 018"]  # one grouped ID
    assert refs("050-123 4567") == ["050-123 4567"]  # one grouped phone number
    assert refs("שנה את הגיל ל-41") == ["41"]  # "ל-" is a prefix, not a word reference
    assert refs("My last name is actually Shalev") == ["Shalev"]  # filler is not part of the name
    assert refs("בעצם השם הפרטי שלי הוא ענבל") == ["ענבל"]  # name after filler is still masked
    assert refs("מה השם הפרטי ושם המשפחה שלך?") == []  # a question is not a name


# ---------------------------------------------------------------------------------------------- live round-7 failures
# Live (GPT-4o mini) failed 2 of 7 bare-answer cases: it assumed ID-first for "card and ID?" and, in Hebrew, stored the
# ID but ignored the code note about the card. Fixes: asked order in the inline note, order-mismatch rejection (same-
# turn retry + one escalation), and the guard round runs on the stronger model.
def id_first_model(self, request):
    """Assigns bare 9-digit references ID-first regardless of the question; follows tool hints when given."""
    last = request.messages[-1]
    if last.role == "user":
        toks = [t for t, n in LEGEND_RE.findall(last.content) if n == "9"]
        return call({"idNumber": toks[0], "cardNumber": toks[1]})
    if last.role == "tool":
        res = json.loads(last.content)
        bad = [i for i in res.get("invalid", []) if i.get("reason") == "answer_order_mismatch"]
        if bad:
            calls = next(m for m in reversed(request.messages) if m.tool_calls)
            sent = json.loads(calls.tool_calls[0].arguments)["fields"]
            return call({i["expected_field"]: sent[i["field"]] for i in bad}, "c3")
    return ChatResult(content="Thanks!")


async def test_order_mismatch_rejected_and_retried(chat, capture, monkeypatch):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", id_first_model)
    case = next(c for c in CASES if c["id"] == "en_unlabeled_card_then_id")
    row = await run_case(chat, case)
    assert row["passed"], row
    models = [kw["model"] for op, kw in capture.calls if op == "chat"]
    assert models[0] == "mock-mini" and "mock-full" in models[1:]  # retry escalated once
    first_user = [m for m in capture.calls[0][1]["messages"] if m["role"] == "user"][-1]["content"]
    assert "asked for, in order: cardNumber, idNumber" in first_user  # asked order next to the values


@pytest.mark.strict_id
async def test_order_not_trusted_when_a_value_fails_validation(chat, monkeypatch):
    """Asked "ID and card?", user typed the card first: the "ID" fails its checksum, so no order mapping is forced and
    the model's (correct) swapped assignment is accepted."""
    case = next(c for c in CASES if c["id"] == "en_unlabeled_id_then_card")

    def smart(self, request):
        last = request.messages[-1]
        if last.role == "user":
            toks = [t for t, n in LEGEND_RE.findall(last.content) if n == "9"]
            return call({"cardNumber": toks[0], "idNumber": toks[1]})
        return ChatResult(content="Thanks!")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", smart)
    _, body = await turn(chat, case["state"], "012345678 000000018", locale="en")
    p = body["state"]["profile"]
    assert (p["idNumber"], p["cardNumber"]) == ("000000018", "012345678")


async def test_guard_round_uses_stronger_model(chat, capture, monkeypatch):
    """Hebrew live failure: only the ID was stored and the note about the card was ignored by mini."""

    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user":
            return call({"idNumber": next(t for t, n in LEGEND_RE.findall(last.content) if n == "9")})
        if last.role == "system" and "VALIDATION (code)" in (last.content or ""):
            return call(dict(re.findall(r"^- (\w+): (.+)$", last.content, flags=re.M)), "c2")
        return ChatResult(content="תודה!")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    case = next(c for c in CASES if c["id"] == "he_unlabeled_id_then_card")
    row = await run_case(chat, case)
    assert row["passed"], row
    calls = [kw for op, kw in capture.calls if op == "chat"]
    guard_round = next(kw for kw in calls if "VALIDATION (code)" in (kw["messages"][-1]["content"] or ""))
    assert guard_round["model"] == "mock-full"
