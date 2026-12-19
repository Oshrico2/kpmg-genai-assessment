"""Regression tests for the round-8 manual live-testing findings (synthetic identities only, no network):

1. PII restoration put the user's ID into the card-number digit-count rule ("must be 000000018 digits"). Root cause: the
   assistant's own history message "a card number is 9 digits" was masked to "[[D3]] [[W5]]"; that reference was not in
   the legend, the model copied the only 9-digit reference it knew (the ID) into the rule, and restoration printed it.
2. Unlabeled ages were missed: "מה גילך?" / "כמה אתה בן?" were not recognized as age questions, request sentences
   ("Please tell me your age.") were ignored next to a question, "גילי 35" had no age cue, and a bare small number
   was ignored when age was not in the last question although age is the only 1-3 digit field.
3. Missing-field tracking drifted across turns: the model relied on earlier wording; a code-computed "still missing"
   note now follows the latest user message.
4. Every individual correction during review must change the profile the browser renders in the review card.
5. Q&A failed with "knowledge index is missing" when a mock index was loaded next to a live Gateway; now a distinct
   INDEX_MODE_MISMATCH error is raised BEFORE any billed embedding call, /ready reports "degraded", and the index
   directory follows AI_MODE when KNOWLEDGE_INDEX_DIR is unset.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest

from evals.fixtures.chat_context_cases import CORRECTIONS, EN_PROFILE, collect_state, review_state
from knowledge.verify_index import verify
from services.ai_gateway.app.providers import mock as mock_mod
from services.ai_gateway.app.providers.base import ChatResult
from services.chat.app.config import ChatSettings
from services.chat.app.main import create_app as chat_app
from services.chat.app.orchestrator import ChatOrchestrator, pending_fields, unapplied_user_values
from shared.contracts.chat import ChatState
from shared.contracts.gateway import EmbeddingResponse, ToolCall, Usage
from shared.privacy.refs import TOKEN_RE, RefKind, RefMap
from shared.privacy.text_sanitizer import ASSISTANT_COLLECT_POLICY, COLLECT_POLICY, sanitize_text
from shared.privacy.vocabulary import get_vocabulary
from tests.conftest import turn

LEGEND_RE = re.compile(r"(\[\[D\d+_[a-z0-9]{4}\]\])=(\d+) digits")
VOCAB = get_vocabulary(8_000)


def call(fields: dict, cid: str = "c1") -> ChatResult:
    return ChatResult(
        content=None,
        tool_calls=[ToolCall(id=cid, name="update_user_profile", arguments=json.dumps({"fields": fields}))],
    )


def _sanitize(text: str, policy, known: list[str] | None = None) -> tuple[str, RefMap]:
    m = RefMap()
    return sanitize_text(text, m, VOCAB, policy=policy, known_values=known, provenance="assistant:h1"), m


# ------------------------------------------------------------------------------- 1. restoration into the rule text
@pytest.mark.parametrize(
    "text",
    [
        "That card number is not valid - a card number must be 9 digits. Could you check it?",
        "An ID must be 9 digits with a valid check digit; age must be 0-120.",
        "Please provide your 9-digit card number; age is between 0 and 120.",
        "מספר תעודת הזהות אינו תקין - 9 ספרות עם ספרת ביקורת תקינה. גיל בין 0 ל-120.",
    ],
)
def test_assistant_rule_phrases_stay_literal_in_history(text):
    masked, m = _sanitize(text, ASSISTANT_COLLECT_POLICY)
    # no number of a rule is masked ("גיל" alone stays masked: it is also a first name)
    assert not [e for e in m.entries() if e.kind is RefKind.DIGITS]
    assert re.findall(r"\d+", TOKEN_RE.sub(" ", masked)) == re.findall(r"\d+", text)
    if not re.search("[֐-׿]", text):
        assert masked == text


def test_assistant_history_still_masks_personal_values():
    text = "Thanks Dana, ID 000000018 saved. A card number must be 9 digits, you said 012345678."
    masked, m = _sanitize(text, ASSISTANT_COLLECT_POLICY, known=["Dana", "000000018"])
    assert "9 digits" in masked
    assert "Dana" not in masked and "000000018" not in masked and "012345678" not in masked
    assert sorted(e.original for e in m.entries()) == ["000000018", "012345678", "Dana"]


def test_user_messages_keep_strict_masking():
    masked, _ = _sanitize("my age is 9 digits? no, I'm 9", COLLECT_POLICY)
    assert not re.search(r"\b9\b", masked)  # user policy is unchanged: every number is masked


def test_restore_never_prints_an_identifier_as_a_digit_count():
    m = RefMap()
    id_tok = m.add("000000018", RefKind.DIGITS, "user:h0")
    nine = m.add("9", RefKind.DIGITS, "assistant:h1")
    age = m.add("41", RefKind.DIGITS, "user:cur")
    out = ChatOrchestrator._restore_reply(
        f"The card number must be {id_tok} digits ({nine}-digit), {id_tok} ספרות. Age {age}, ID {id_tok}.", m
    )
    assert out == "The card number must be 9 digits (9-digit), 9 ספרות. Age 41, ID 000000018."


async def test_card_rule_reply_never_contains_the_id(chat, capture, monkeypatch):
    """End to end: the history rule sentence reaches the model literally, the ID stays masked, and even a model that
    copies the ID reference into the rule produces "9 digits" for the user."""
    state = collect_state(
        "en",
        {"firstName": "Dana", "lastName": "Rosenfeld", "idNumber": "000000018"},
        [
            (
                "Hi, I'm Dana Rosenfeld, ID 000000018, card 12345",
                "Thanks Dana! I saved your ID. The card number must be 9 digits - could you check it?",
            ),
        ],
    )

    def copy_id_into_rule(self, request):
        id_ref = next(t for t, n in LEGEND_RE.findall(request.messages[2].content) if n == "9")
        return ChatResult(content=f"Sorry, a card number must be {id_ref} digits. Please send it again.")

    monkeypatch.setattr(mock_mod.MockProvider, "_collect", copy_id_into_rule)
    code, body = await turn(chat, state, "it is 1234", locale="en")
    assert code == 200, body
    assert "000000018" not in body["reply"] and "must be 9 digits" in body["reply"]
    sent = capture.calls[0][1]["messages"]
    assistant_hist = next(m["content"] for m in sent if m["role"] == "assistant")
    assert "must be 9 digits" in assistant_hist
    assert "000000018" not in capture.blob() and "dana" not in capture.blob()


# ------------------------------------------------------------------------------- 2. unlabeled ages
def _state(assistant: str, phase: str = "collect", **profile) -> ChatState:
    return ChatState.model_validate(
        {
            "phase": phase,
            "profile": profile,
            "history": [
                {"role": "user", "content": "hi", "phase": phase},
                {"role": "assistant", "content": assistant, "phase": phase},
            ],
        }
    )


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("מה גילך?", ["age"]),
        ("תודה! כמה אתה בן?", ["age"]),
        ("מעולה. אשמח לדעת את גילך ואת המין שלך.", ["age", "gender"]),
        ("מה גילך ומה מספר תעודת הזהות שלך?", ["age", "idNumber"]),
        ("Got it. Please tell me your age. What is your HMO?", ["age", "hmo"]),
        ("Thanks! How many years old are you?", ["age"]),
        ("I saved your ID. How old are you?", ["age"]),  # acknowledgements still do not count
        ("שמרתי את מספר תעודת הזהות. מה גילך?", ["age"]),  # "מספר" is not the request verb "ספר"
    ],
)
def test_age_questions_recognized(question, expected):
    assert pending_fields(_state(question)) == expected


@pytest.mark.parametrize(
    ("question", "message"),
    [
        ("מה גילך?", "35"),
        ("מה גילך?", "גילי 35"),
        ("Got it. Please tell me your age. What is your HMO?", "35, maccabi"),
        ("What is your HMO?", "maccabi 35"),  # age is the only missing 1-3 digit field
        ("What is your gender?", "male, 35 yo"),
        ("מה המין שלך?", "זכר 35"),
    ],
)
def test_unlabeled_age_detected(question, message):
    s = _state(question)
    m = RefMap()
    cur = sanitize_text(message, m, VOCAB, policy=COLLECT_POLICY, provenance="user:cur")
    note = unapplied_user_values(cur, m, s, pending_fields(s)) or ""
    age_tok = next(e.token for e in m.entries() if e.original == "35")
    assert f"- age: {age_tok}" in note


def test_bare_number_inside_other_content_is_not_an_age():
    s = _state("What is your HMO?")
    m = RefMap()
    cur = sanitize_text("maccabi, I have 3 children", m, VOCAB, policy=COLLECT_POLICY, provenance="user:cur")
    note = unapplied_user_values(cur, m, s, pending_fields(s)) or ""
    assert [ln for ln in note.splitlines() if ln.startswith("- ")] == ["- hmo: maccabi"]


def passive_then_cooperative(self, request):
    """Live failure mode: no tool call for a bare age; applies the code note when given one."""
    last = request.messages[-1]
    if last.role == "system" and "VALIDATION (code)" in (last.content or ""):
        return call(dict(re.findall(r"^- (\w+): (.+)$", last.content, flags=re.M)), "c2")
    return ChatResult(content="תודה!")


@pytest.mark.parametrize(
    ("question", "message", "locale"),
    [("מה גילך?", "35", "he"), ("כמה אתה בן?", "35", "he"), ("Which HMO are you with?", "clalit 35", "en")],
)
async def test_bare_age_is_stored(chat, monkeypatch, question, message, locale):
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", passive_then_cooperative)
    state = collect_state(
        locale, {"firstName": "Dana", "lastName": "Rosenfeld"}, [("שלום, אני דנה רוזנפלד", question)]
    )
    code, body = await turn(chat, state, message, locale=locale)
    assert code == 200, body
    assert body["state"]["profile"]["age"] == 35


# ------------------------------------------------------------------------------- 3. missing-field tracking
async def test_missing_fields_note_follows_the_profile_across_turns(chat, capture):
    """The real mock provider over three turns: the code-computed note after the latest message always matches the
    profile the browser holds (and the response fieldStatus)."""
    state: dict = {}
    for msg in ["Hi, my name is Dana Rosenfeld", "I'm 41, female", "ID 000000018, Maccabi gold"]:
        before = [
            f for f, st in ChatState.model_validate(state).profile.model_dump().items() if st in (None, "")
        ]
        capture.calls.clear()
        code, body = await turn(chat, state, msg, locale="en")
        assert code == 200, body
        latest_user = [m for m in capture.calls[0][1]["messages"] if m["role"] == "user"][-1]["content"]
        noted = re.search(r"fields still missing before this message: ([^)]*)\)", latest_user).group(1)
        assert noted.split(", ") == before
        state = body["state"]
        assert [f for f, st in body["fieldStatus"].items() if st != "valid"] == [
            f for f, v in state["profile"].items() if v in (None, "")
        ]
    assert state["profile"]["age"] == 41 and state["profile"]["idNumber"] == "000000018"


async def test_no_missing_note_during_review(chat, capture):
    await turn(chat, review_state("en"), "looks good?", locale="en")
    latest_user = [m for m in capture.calls[0][1]["messages"] if m["role"] == "user"][-1]["content"]
    assert "still missing" not in latest_user


# ------------------------------------------------------------------------------- 4. corrections update the card
def latest_value_model(field: str):
    """Applies the correction from the latest message only and forgets request_confirmation (live failure mode)."""

    def fake(self, request):
        last = request.messages[-1]
        if last.role != "user":
            return ChatResult(content="Updated.")
        text = last.content.split("\n(references:", 1)[0]
        if field in ("hmo", "tier", "gender"):
            value = {
                "hmo": "clalit",
                "tier": "silver",
                "gender": "male" if "male" in text or "Correction" in text else "female",
            }[field]
        else:
            toks = [t for t in TOKEN_RE.finditer(text)]
            value = toks[-1].group(0)
        return call({field: value})

    return fake


@pytest.mark.parametrize("locale", ["en", "he"])
@pytest.mark.parametrize("field", list(EN_PROFILE))
async def test_each_individual_correction_updates_the_displayed_profile(chat, monkeypatch, locale, field):
    msg, expected = CORRECTIONS[locale][field]
    monkeypatch.setattr(mock_mod.MockProvider, "_collect", latest_value_model(field))
    start = review_state(locale)
    code, body = await turn(chat, start, msg, locale=locale)
    assert code == 200, body
    st = body["state"]
    # what chat.js renders: phase review + review.revision == profileRevision -> card from state.profile
    assert st["phase"] == "review" and st["review"]["revision"] == st["profileRevision"] == 7
    assert st["profile"][field] == expected
    assert {k: v for k, v in st["profile"].items() if k != field} == {
        k: v for k, v in start["profile"].items() if k != field
    }
    assert any(e["type"] == "show_review" and e["revision"] == 7 for e in body["events"])


# ------------------------------------------------------------------------------- 5. index / gateway mode
class LiveReportingGateway:
    """Duck-typed Gateway client that reports live mode; counts (billed) embedding calls."""

    def __init__(self, ready_ok: bool = True):
        self.ready_ok = ready_ok
        self.embed_calls = 0

    async def get_json(self, path: str) -> dict:
        if not self.ready_ok:
            raise httpx.ConnectError("down")
        assert path == "/ready"
        return {"status": "ready", "mode": "live"}

    async def embed(self, req):
        self.embed_calls += 1
        return EmbeddingResponse(
            vectors=[[1.0] + [0.0] * 1535], dimensions=1536, model_alias="emb", mode="live", usage=Usage()
        )

    async def chat(self, req):  # pragma: no cover - never reached
        raise AssertionError("no chat call expected")

    async def aclose(self) -> None:
        return None


def _qa_state(app) -> dict:
    st = ChatState.model_validate({"phase": "qa", "profile": EN_PROFILE, "profileRevision": 8})
    return {
        **json.loads(st.model_dump_json()),
        "confirmation": {"revision": 8, "token": app.state.orchestrator.sign(st)},
    }


@pytest.mark.parametrize("ready_ok", [True, False])
async def test_mock_index_with_live_gateway_is_a_clear_mismatch(chat_settings, ready_ok):
    gw = LiveReportingGateway(ready_ok=ready_ok)
    app = chat_app(chat_settings, gateway=gw)  # synthetic MOCK index
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://chat") as client:
        code, body = await turn(client, _qa_state(app), "Is acupuncture covered?", locale="en")
        assert code == 503 and body["error"]["code"] == "INDEX_MODE_MISMATCH"
        assert "missing" not in body["error"]["message"].lower()
        # known Gateway mode -> refused before the billed query embedding; unknown -> right after it
        assert gw.embed_calls == (0 if ready_ok else 1)
        ready = (await client.get("/ready")).json()
        if ready_ok:
            assert ready["status"] == "degraded" and ready["index_matches_gateway"] is False


async def test_ready_reports_matching_index(chat):
    ready = (await chat.get("/ready")).json()
    assert (
        ready["status"] == "ready"
        and ready["gateway_mode"] == "mock"
        and ready["index_matches_gateway"] is True
    )


def test_index_dir_follows_ai_mode_unless_set():
    assert ChatSettings(_env_file=None).index_dir == "knowledge/index"
    assert ChatSettings(_env_file=None, AI_MODE="live").index_dir == "knowledge/index_live"
    assert ChatSettings(_env_file=None, AI_MODE="live", KNOWLEDGE_INDEX_DIR="x/y").index_dir == "x/y"
    assert (
        ChatSettings(_env_file=None, AI_MODE="live", KNOWLEDGE_INDEX_DIR=" ").index_dir
        == "knowledge/index_live"
    )


def test_verify_index(synthetic_index, tmp_path):
    from tests.conftest import KB_FIXTURE

    assert verify(synthetic_index, KB_FIXTURE, "mock") == []
    assert verify(synthetic_index, KB_FIXTURE, "live") == [
        "index embedding_mode is 'mock' but the AI mode is 'live'"
    ]
    assert verify(tmp_path, KB_FIXTURE) == [f"no index at {tmp_path} (manifest.json missing)"]


LIVE_INDEX = Path(__file__).resolve().parents[2] / "knowledge" / "index_live"


@pytest.mark.skipif(not (LIVE_INDEX / "manifest.json").exists(), reason="generated live index is local-only")
def test_local_live_index_is_consistent():
    """Offline check of the git-ignored live index (no Azure calls): mode, sources, parser, shapes, fingerprint."""
    assert verify(LIVE_INDEX, expect_mode="live") == []
