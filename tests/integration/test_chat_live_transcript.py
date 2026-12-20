"""Replays the owner's round-8 live transcript with SYNTHETIC identities (no network).

Observed live (GPT-4o mini + validation guard on GPT-4o):
1. "<first> <last> (28)" after "what is your first name?" -> the guard mapped BOTH words to firstName.
2. "I'm <first> <last>, age 28 + <ID>" after "what is your last name?" -> the stored multi-word first name was masked as ONE
   reference and the guard proposed it as lastName -> first and last name both "<first> <last>"; the bare ID was
   ignored (both ID and card were missing, so code did not flag it) and the model asked for it again.
3. In review, "קוראים לי <first> <last>" / "שם פרטי <first> שם משפחה <last>" could not repair it: the model only had one
   reference for the whole stored name.
"""

from __future__ import annotations

import json
import re

import pytest

from evals.fixtures.chat_context_cases import collect_state
from evals.fixtures.chat_manual_cases import CANARIES as MANUAL_CANARIES
from evals.fixtures.chat_manual_cases import CASES as MANUAL_CASES
from evals.fixtures.chat_manual_cases import score as manual_score
from evals.runners.chat_eval import canary_leaks
from services.ai_gateway.app.providers import mock as mock_mod
from services.ai_gateway.app.providers.base import ChatResult
from services.chat.app.orchestrator import PROMPTS, unapplied_user_values
from shared.contracts.chat import ChatState
from shared.contracts.gateway import ToolCall
from shared.privacy.refs import TOKEN_RE, RefMap
from shared.privacy.text_sanitizer import COLLECT_POLICY, sanitize_text
from shared.privacy.vocabulary import get_vocabulary
from tests.conftest import turn

FIRST, LAST, FULL = "דנה", "לוי", "דנה לוי"  # synthetic; both words are masked like the live name was
NOTE_LINE = re.compile(r"^- (\w+): (\S+(?: \S+)?)$", re.M)


def call(fields: dict, cid: str) -> ChatResult:
    return ChatResult(
        content=None,
        tool_calls=[ToolCall(id=cid, name="update_user_profile", arguments=json.dumps({"fields": fields}))],
    )


def make_model(merge_names: bool = False):
    """Live-like: on the user's message it either stores nothing or (merge_names) stores ALL name references as the
    first name; it follows the code's validation note; it asks for confirmation when the tool says complete."""
    seen_notes: list[str] = []

    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user" and merge_names:
            words = re.findall(r"\[\[W\d+_[a-z0-9]{4}\]\]", last.content.split("\n(references:")[0])
            if words:
                return call({"firstName": " ".join(words)}, "m1")
        if last.role == "system" and "VALIDATION (code)" in (last.content or ""):
            seen_notes.append(last.content)
            return call(dict(NOTE_LINE.findall(last.content)), "g1")
        if last.role == "tool" and json.loads(last.content).get("complete"):
            return ChatResult(
                content=None, tool_calls=[ToolCall(id="rc", name="request_confirmation", arguments="{}")]
            )
        return ChatResult(content="תודה!")

    fake.seen_notes = seen_notes  # type: ignore[attr-defined]
    return fake


GREETING = [("שלום מה שלומך", "שלום! אני בסדר, תודה. מה השם הפרטי שלך?")]


@pytest.mark.parametrize("merge_names", [False, True])
async def test_full_name_answer_to_first_name_question_fills_both_fields(chat, monkeypatch, merge_names):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", make_model(merge_names))
    code, body = await turn(chat, collect_state("he", {}, GREETING), f"{FULL} (28)", locale="he")
    assert code == 200, body
    p = body["state"]["profile"]
    assert (p["firstName"], p["lastName"], p["age"]) == (FIRST, LAST, 28)


async def test_restated_name_never_becomes_the_last_name_and_bare_id_is_not_ignored(
    chat, capture, monkeypatch
):
    model = make_model()
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", model)
    state = collect_state(
        "he", {"firstName": FULL, "age": 28}, [*GREETING, (f"{FULL} (28)", "תודה! מה שם המשפחה שלך?")]
    )
    code, body = await turn(chat, state, f"אני {FULL} בן 28\n000000018", locale="he")
    assert code == 200, body
    p = body["state"]["profile"]
    assert (p["firstName"], p["lastName"]) == (
        FIRST,
        LAST,
    )  # the merged first name is split, never duplicated
    assert p["idNumber"] == ""  # ID vs card is not decided by code ...
    assert (
        "idNumber or cardNumber" in model.seen_notes[0]
    )  # ... but the model is told it was given (store or ask)
    assert "000000018" not in capture.blob() and FIRST not in capture.blob()


def review_with_merged_names() -> dict:
    st = collect_state(
        "he",
        {
            "firstName": FULL,
            "lastName": FULL,
            "idNumber": "000000018",
            "gender": "male",
            "age": 28,
            "hmo": "maccabi",
            "cardNumber": "123123123",
            "tier": "gold",
        },
        [*GREETING, ("000000018 זכר מכבי זהב 123123123", "תודה! אנא עבור על הסיכום ואשר, או כתוב מה לתקן.")],
    )
    st.update(phase="review", profileRevision=6, review={"revision": 6})
    return st


@pytest.mark.parametrize("message", [f"קוראים לי {FULL}", f"שם פרטי {FIRST} שם משפחה {LAST}"])
async def test_review_restatement_repairs_merged_names(chat, monkeypatch, message):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", make_model())
    code, body = await turn(chat, review_with_merged_names(), message, locale="he")
    assert code == 200, body
    st = body["state"]
    assert (st["profile"]["firstName"], st["profile"]["lastName"]) == (FIRST, LAST)
    assert st["phase"] == "review" and st["review"]["revision"] == st["profileRevision"] == 7


def test_known_multi_word_name_gets_one_reference_per_word():
    m = RefMap()
    out = sanitize_text(
        f"קוראים לי {FULL}",
        m,
        get_vocabulary(8_000),
        policy=COLLECT_POLICY,
        known_values=[FULL],
        provenance="user:cur",
    )
    toks = TOKEN_RE.findall(out)
    assert len(toks) == 2 and FIRST not in out and LAST not in out
    assert m.restore(out) == f"קוראים לי {FULL}"


@pytest.mark.strict_id
def test_bare_nine_digits_that_fail_the_id_checksum_can_only_be_the_card():
    m = RefMap()
    cur = sanitize_text("123456789", m, get_vocabulary(8_000), policy=COLLECT_POLICY, provenance="user:cur")
    note = unapplied_user_values(cur, m, ChatState()) or ""
    assert "- cardNumber: " in note and "idNumber or cardNumber" not in note


def test_bare_nine_digits_are_ambiguous_between_id_and_card_by_default():
    """Default mode accepts any 9-digit ID, so an unlabelled 9-digit number with both fields open is never guessed:
    the note asks the model to store it from context or ask the user."""
    m = RefMap()
    cur = sanitize_text("123456789", m, get_vocabulary(8_000), policy=COLLECT_POLICY, provenance="user:cur")
    note = unapplied_user_values(cur, m, ChatState()) or ""
    assert "idNumber or cardNumber" in note and "123456789" not in note


def test_prompt_handles_small_talk_and_names():
    from services.chat.app.orchestrator import COLLECT_PROMPT_VERSION

    text = (PROMPTS / f"{COLLECT_PROMPT_VERSION}.md").read_text(encoding="utf-8")
    assert "small talk" in text and "first name + last name" in text and "never" in text.lower()


async def test_small_talk_reaches_the_model_and_names_stay_masked(chat, capture):
    """ "שלום מה שלומך" reached the model as "שלום מה [[W1]]" (the model could not see the question)."""
    code, body = await turn(chat, {}, f"שלום, מה שלומך? קוראים לי {FULL}", locale="he")
    assert code == 200, body
    sent = [m for m in capture.calls[0][1]["messages"] if m["role"] == "user"][-1]["content"]
    assert "מה שלומך" in sent and FIRST not in sent and LAST not in sent


@pytest.mark.parametrize("case", MANUAL_CASES, ids=[c["id"] for c in MANUAL_CASES])
async def test_manual_suite_scenarios_mock(chat, capture, case):
    """The live round-8 scenario set through the real mock provider: protocol, state and privacy (not model quality)."""
    state, replies, error = json.loads(json.dumps(case["state"])), [], None
    for msg in case["turns"]:
        code, body = await turn(chat, state, msg, locale=case["locale"])
        if code != 200:
            error = body["error"]["code"]
            break
        state, replies = body["state"], [*replies, body["reply"]]
    row = manual_score(case, state, replies, error)
    assert row["passed"], row
    assert canary_leaks([json.dumps(kw, ensure_ascii=False) for _, kw in capture.calls], MANUAL_CANARIES) == 0


def test_canary_scan_detects_leaks():
    assert canary_leaks(['{"content": "hi ודנה, ID 000000018"}'], ["דנה", "000000018", "לוי"]) == 2
    assert canary_leaks(['{"content": "[[W1_ab12]] לעידוד"}'], ["עידו"]) == 0  # substring of a public word


async def test_model_puts_full_name_into_last_name_then_guard_splits(chat, monkeypatch):
    """Live round-8 failure: asked for the last name with a merged first name, the model itself stored BOTH words as
    the last name; the guard judged the mutated profile (last name "valid") and proposed nothing -> first == last."""
    model = make_model()

    def fake(self, request):
        last = request.messages[-1]
        if last.role == "user":
            words = re.findall(r"\[\[W\d+_[a-z0-9]{4}\]\]", last.content.split("\n(references:")[0])
            return call({"lastName": " ".join(words)}, "m1")
        return model(self, request)

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", fake)
    state = collect_state(
        "he", {"firstName": FULL, "age": 28}, [*GREETING, (f"{FULL} (28)", "תודה! מה שם המשפחה שלך?")]
    )
    code, body = await turn(chat, state, f"אני {FULL} בן 28\n000000018", locale="he")
    assert code == 200, body
    p = body["state"]["profile"]
    assert (p["firstName"], p["lastName"]) == (FIRST, LAST)
