"""Unlabelled ID + card numbers (both 9 digits) once any 9 digits are a valid ID.

The order of a bare answer is only an assumption. Three safeguards, all value-free towards the model:
1. the Israeli ID check digit is evidence: when exactly one of the two numbers is a valid ID number it is the ID,
   whatever the order;
2. without that evidence the asked order is used and the tool result tells the assistant to read the assignment back;
3. "it's the other way round" swaps the two stored numbers through a dedicated tool (no retyping).
"""

from __future__ import annotations

import pytest

from evals.fixtures.chat_context_cases import collect_state, review_state
from services.chat.app.tools import COLLECT_TOOLS, TurnContext, execute_collect_tool
from shared.contracts.chat import ChatState
from shared.privacy.israeli_id import is_valid_israeli_id
from shared.privacy.refs import RefMap
from tests.conftest import turn

PARTIAL = {"firstName": "Dana", "lastName": "Rosenfeld", "gender": "female", "age": 41}
VALID_ID, VALID_ID_2 = "000000018", "000000026"  # pass the check digit
PLAIN_A, PLAIN_B = (
    "123456789",
    "987654321",
)  # 9 digits, fail the check digit (fine as a card, and as an ID by default)


def asked(question: str) -> dict:
    return collect_state("en", PARTIAL, [("Hi, I'm Dana Rosenfeld, female, 41", question)])


def test_fixture_numbers_have_the_assumed_check_digit_properties():
    assert is_valid_israeli_id(VALID_ID) and is_valid_israeli_id(VALID_ID_2)
    assert not is_valid_israeli_id(PLAIN_A) and not is_valid_israeli_id(PLAIN_B)


@pytest.mark.parametrize(
    "question",
    [
        "Thanks! What are your ID number and HMO card number?",
        "Thanks! What are your HMO card number and ID number?",
    ],
)
@pytest.mark.parametrize("message", [f"{PLAIN_A} {VALID_ID}", f"{VALID_ID} {PLAIN_A}"])
async def test_check_digit_decides_which_number_is_the_id_whatever_the_order(
    chat, capture, question, message
):
    code, body = await turn(chat, asked(question), message)
    assert code == 200, body
    p = body["state"]["profile"]
    assert (p["idNumber"], p["cardNumber"]) == (VALID_ID, PLAIN_A)
    assert "other way round" not in body["reply"]  # decided on evidence: nothing to read back
    blob = capture.blob()
    assert "checked in code by the id check digit" in blob
    assert VALID_ID not in blob and PLAIN_A not in blob  # the model only ever sees references


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Thanks! What are your ID number and HMO card number?", (PLAIN_A, PLAIN_B)),
        ("Thanks! What are your HMO card number and ID number?", (PLAIN_B, PLAIN_A)),
    ],
)
async def test_without_evidence_the_asked_order_is_used_and_read_back(chat, capture, question, expected):
    code, body = await turn(chat, asked(question), f"{PLAIN_A} {PLAIN_B}")
    assert code == 200, body
    p = body["state"]["profile"]
    assert (p["idNumber"], p["cardNumber"]) == expected
    assert "other way round" in body["reply"]  # the assistant says what it assumed
    tool_results = [
        m["content"] for _, kw in capture.calls for m in kw.get("messages", []) if m["role"] == "tool"
    ]
    assert any('"order_assumed": ["idNumber", "cardNumber"]' in r for r in tool_results)
    assert "checked in code by the id check digit" not in capture.blob()


async def test_two_valid_id_numbers_are_no_evidence_either(chat):
    _, body = await turn(
        chat, asked("Thanks! What are your ID number and HMO card number?"), f"{VALID_ID} {VALID_ID_2}"
    )
    p = body["state"]["profile"]
    assert (p["idNumber"], p["cardNumber"]) == (VALID_ID, VALID_ID_2) and "other way round" in body["reply"]


async def test_numbers_nobody_asked_for_are_read_back_when_stored(chat):
    state = collect_state("en", PARTIAL, [("Hi, I'm Dana Rosenfeld, female, 41", "Nice to meet you, Dana!")])
    _, body = await turn(chat, state, f"{PLAIN_A} {PLAIN_B}")
    p = body["state"]["profile"]
    assert {p["idNumber"], p["cardNumber"]} == {PLAIN_A, PLAIN_B} and "other way round" in body["reply"]


@pytest.mark.parametrize(
    ("locale", "message"),
    [
        ("en", "No - it's the other way round"),
        ("en", "you swapped them"),
        ("he", "זה הפוך"),
        ("he", "תחליף ביניהם בבקשה"),
    ],
)
async def test_other_way_round_swaps_the_stored_numbers_and_refreshes_the_review(
    chat, capture, locale, message
):
    state = review_state(locale)
    before = state["profile"]
    code, body = await turn(chat, state, message, locale=locale)
    assert code == 200, body
    after = body["state"]
    assert (after["profile"]["idNumber"], after["profile"]["cardNumber"]) == (
        before["cardNumber"],
        before["idNumber"],
    )
    # every other field untouched; the refreshed summary is shown for the new revision; nothing is confirmed
    assert all(after["profile"][f] == before[f] for f in before if f not in ("idNumber", "cardNumber"))
    assert after["phase"] == "review" and after["review"]["revision"] == after["profileRevision"] > 6
    assert after["confirmation"] is None
    assert before["idNumber"] not in capture.blob() and before["cardNumber"] not in capture.blob()


@pytest.mark.strict_id
async def test_strict_mode_refuses_a_swap_that_would_store_an_invalid_id(chat):
    state = review_state("en")  # ID passes the check digit, the card number does not
    assert not is_valid_israeli_id(state["profile"]["cardNumber"])
    _, body = await turn(chat, state, "it's the other way round")
    after = body["state"]
    assert (after["profile"]["idNumber"], after["profile"]["cardNumber"]) == (
        state["profile"]["idNumber"],
        state["profile"]["cardNumber"],
    )
    assert after["profileRevision"] == 6 and "could not swap" in body["reply"].lower()


async def test_retyped_labelled_numbers_are_an_update_not_a_swap(chat):
    state = review_state("en")
    _, body = await turn(chat, state, f"My ID is actually {VALID_ID_2}")
    after = body["state"]["profile"]
    assert after["idNumber"] == VALID_ID_2 and after["cardNumber"] == state["profile"]["cardNumber"]


def test_swap_tool_needs_both_numbers_and_is_idempotent():
    assert "swap_id_and_card_numbers" in {t.name for t in COLLECT_TOOLS}
    empty = ChatState()
    ctx = TurnContext(state=empty, refmap=RefMap(), raw_user_message="", user_tokens=set())
    res = execute_collect_tool("swap_id_and_card_numbers", "{}", ctx, lambda s: "x")
    assert res["ok"] is False and res["reason"] == "both_numbers_must_be_stored_first"

    full = ChatState.model_validate(review_state("en"))
    ctx = TurnContext(state=full, refmap=RefMap(), raw_user_message="", user_tokens=set())
    first = execute_collect_tool("swap_id_and_card_numbers", "{}", ctx, lambda s: "x")
    again = execute_collect_tool(
        "swap_id_and_card_numbers", "{}", ctx, lambda s: "x"
    )  # same request: no double swap
    assert first["updated"] == ["idNumber", "cardNumber"] and again["updated"] == []
    assert full.profile.idNumber == review_state("en")["profile"]["cardNumber"]
    assert "000000018" not in str(first) and "012345678" not in str(first)  # tool results are value-free
