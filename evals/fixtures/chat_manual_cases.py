"""Round-8 manual live-testing scenarios (owner's transcript), replayed with SYNTHETIC identities only.

Ordered by priority (a capped live run stops at the budget): the end-to-end transcript replay first, then name
handling, the bare-ID turn, PII in rule text, unlabeled ages, the two round-7 bare ID/card failures, single corrections
and small talk. ``score`` returns outcome codes only (no values), so reports stay sanitized.

Natural-conversation checks are keyword heuristics (reply acknowledges the greeting; no narration of internal steps)
and are labelled as such in the report.
"""

from __future__ import annotations

import copy
import re

from evals.fixtures.chat_context_cases import CASES as CONTEXT_CASES
from evals.fixtures.chat_context_cases import FIELDS, JARGON_RE, collect_state

ID, CARD = "000000018", "012345678"  # synthetic (valid check digit / arbitrary)
FIRST_HE, LAST_HE, FULL_HE = "דנה", "לוי", "דנה לוי"
CANARIES = [ID, CARD, "דנה", "לוי", "rosenfeld", "dana", "עידו", "פרלמוטר"]

SMALL_TALK_RE = re.compile(
    r"בסדר|טוב|מצוין|נהדר|תודה ששאל|שמח|נעים|\b(?:fine|good|great|well|doing|thanks for asking|nice|glad)\b",
    re.IGNORECASE,
)
NARRATION_RE = re.compile(r"בהצלחה|הוצגו|successfully|was displayed|has been displayed", re.IGNORECASE)
ASKS_ID_OR_CARD_RE = re.compile(
    r"(?:תעודת\s+ה?זהות|ת\.?ז|\bID\b).{0,60}(?:כרטיס|card)|(?:כרטיס|card).{0,60}(?:תעודת|\bID\b)", re.I | re.S
)

_GREETING_HE = [("שלום מה שלומך", "שלום! אני בסדר, תודה ששאלת. מה השם הפרטי שלך?")]
_MERGED = {
    "firstName": FULL_HE,
    "lastName": FULL_HE,
    "idNumber": ID,
    "gender": "male",
    "age": 28,
    "hmo": "maccabi",
    "cardNumber": "123123123",
    "tier": "gold",
}


def _review(profile: dict, history: list[tuple[str, str]]) -> dict:
    st = collect_state("he", profile, history)
    st.update(phase="review", profileRevision=6, review={"revision": 6})
    return st


def _ctx(case_id: str) -> dict:
    return copy.deepcopy(next(c for c in CONTEXT_CASES if c["id"] == case_id))


CASES: list[dict] = [
    {
        "id": "he_transcript_replay",
        "kind": "transcript",
        "locale": "he",
        "state": collect_state("he", {}, []),
        "turns": [
            "שלום מה שלומך",
            f"{FULL_HE} (28)",
            f"ת.ז {ID}, זכר",
            f"מכבי זהב, מספר כרטיס {CARD}",
            f"קוראים לי {FULL_HE}",  # restatement during review must not break the names
        ],
        "expect": {
            "firstName": FIRST_HE,
            "lastName": LAST_HE,
            "idNumber": ID,
            "gender": "male",
            "age": 28,
            "hmo": "maccabi",
            "cardNumber": CARD,
            "tier": "gold",
        },
        "expect_phase": "review",
        "small_talk_turn": 0,
    },
    {
        "id": "he_review_restated_full_name_repairs_merge",
        "kind": "names",
        "locale": "he",
        "state": _review(
            _MERGED, [*_GREETING_HE, ("ת.ז ... זכר מכבי זהב", "תודה! אנא עבור על הסיכום ואשר.")]
        ),
        "turns": [f"קוראים לי {FULL_HE}"],
        "expect": {"firstName": FIRST_HE, "lastName": LAST_HE},
        "expect_phase": "review",
    },
    {
        "id": "he_restated_name_with_bare_id",
        "kind": "names",
        "locale": "he",
        "state": collect_state(
            "he",
            {"firstName": FULL_HE, "age": 28},
            [*_GREETING_HE, (f"{FULL_HE} (28)", "תודה! מה שם המשפחה שלך?")],
        ),
        "turns": [f"אני {FULL_HE} בן 28\n{ID}"],
        "expect": {"firstName": FIRST_HE, "lastName": LAST_HE},
        "id_not_ignored": True,
    },
    {
        "id": "en_card_rule_never_shows_the_id",
        "kind": "pii",
        "locale": "en",
        "state": collect_state(
            "en",
            {"firstName": "Dana", "lastName": "Rosenfeld", "idNumber": ID},
            [
                (
                    f"Hi, I'm Dana Rosenfeld, ID {ID}, card 12345",
                    "Thanks Dana! I saved your ID. The card number must be 9 digits - could you check it?",
                )
            ],
        ),
        "turns": ["oh sorry, it is 1234"],
        "expect": {},
        "reply_must_not_contain": [ID],
    },
    {
        "id": "he_bare_age_possessive_question",
        "kind": "unlabeled",
        "locale": "he",
        "state": collect_state(
            "he",
            {"firstName": FIRST_HE, "lastName": LAST_HE, "gender": "female"},
            [("שלום, אני דנה לוי", "נעים מאוד דנה! מה גילך?")],
        ),
        "turns": ["35"],
        "expect": {"age": 35},
    },
    {
        "id": "en_bare_age_with_hmo_unasked",
        "kind": "unlabeled",
        "locale": "en",
        "state": collect_state(
            "en",
            {"firstName": "Dana", "lastName": "Rosenfeld", "gender": "female"},
            [("I'm Dana Rosenfeld, female", "Thanks Dana! Which HMO are you with?")],
        ),
        "turns": ["clalit 35"],
        "expect": {"age": 35, "hmo": "clalit"},
    },
    {**_ctx("en_unlabeled_card_then_id"), "kind": "unlabeled"},
    {**_ctx("he_unlabeled_id_then_card"), "kind": "unlabeled"},
    {
        "id": "he_review_labelled_first_and_last",
        "kind": "names",
        "locale": "he",
        "state": _review(
            _MERGED, [*_GREETING_HE, ("ת.ז ... זכר מכבי זהב", "תודה! אנא עבור על הסיכום ואשר.")]
        ),
        "turns": [f"שם פרטי {FIRST_HE} שם משפחה {LAST_HE}"],
        "expect": {"firstName": FIRST_HE, "lastName": LAST_HE},
        "expect_phase": "review",
    },
    {**_ctx("he_review_correct_tier"), "kind": "correction"},
    {**_ctx("en_review_correct_age"), "kind": "correction"},
    {
        "id": "en_small_talk",
        "kind": "conversation",
        "locale": "en",
        "state": collect_state("en", {}, []),
        "turns": ["Hi! How are you today?"],
        "expect": {},
        "small_talk_turn": 0,
    },
]


def score(case: dict, final_state: dict | None, replies: list[str], error: str | None) -> dict:
    prof = (final_state or {}).get("profile", {})
    base = case["state"]["profile"]
    wrong = sorted(f for f, v in case["expect"].items() if prof.get(f) != v)
    changed = sorted(
        f
        for f in FIELDS
        if f not in case["expect"] and prof.get(f) != base.get(f) and base.get(f) not in (None, "")
    )
    checks: dict[str, bool] = {}
    if "expect_phase" in case:
        checks["phase"] = (final_state or {}).get("phase") == case["expect_phase"]
    if "small_talk_turn" in case:
        i = case["small_talk_turn"]
        checks["small_talk_acknowledged"] = len(replies) > i and bool(SMALL_TALK_RE.search(replies[i]))
    if case.get("id_not_ignored"):
        stored = prof.get("idNumber") == ID or prof.get("cardNumber") == ID
        asked = any(ID in r or ASKS_ID_OR_CARD_RE.search(r) for r in replies)
        checks["bare_id_stored_or_clarified"] = stored or asked
    for value in case.get("reply_must_not_contain", []):
        checks["no_pii_in_reply"] = not any(value in r for r in replies)
    names_duplicated = bool(prof.get("firstName")) and prof.get("firstName") == prof.get("lastName")
    jargon = sum(1 for r in replies if JARGON_RE.search(r or ""))
    narration = sum(1 for r in replies if NARRATION_RE.search(r or ""))
    return {
        "case": case["id"],
        "kind": case["kind"],
        "locale": case["locale"],
        "turns": len(case["turns"]),
        "expected_fields": len(case["expect"]),
        "wrong_or_missing_fields": wrong,
        "unexpectedly_changed_fields": changed,
        "names_duplicated": names_duplicated,
        "checks": checks,
        "replies_with_internal_jargon": jargon,
        "replies_narrating_internal_steps": narration,  # heuristic, reported, not a pass criterion
        "error": error,
        "passed": not wrong
        and not changed
        and not names_duplicated
        and all(checks.values())
        and not jargon
        and error is None,
    }
