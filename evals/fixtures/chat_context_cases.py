"""Conversation-context scenarios shared by the mock regression tests and the (billed, opt-in) live eval.

Every case starts from a browser-owned state (synthetic identities only) and sends one or more user turns.
- ``review_correction``: a single-field correction during review, for all 8 fields, in Hebrew and English. The
  history deliberately contains superseded values (an invalid ID, an earlier age) that must never come back.
- ``unlabeled``: bare answers given in the order of the assistant's previous question.
- ``revert``: a correction followed by a change of another field; the corrected value must survive.

``score`` returns outcome codes only (no values), so live reports stay sanitized.
"""

from __future__ import annotations

import copy
import re

FIELDS = ["firstName", "lastName", "idNumber", "gender", "age", "hmo", "cardNumber", "tier"]

EN_PROFILE = {
    "firstName": "Dana",
    "lastName": "Rosenfeld",
    "idNumber": "000000018",
    "gender": "female",
    "age": 41,
    "hmo": "maccabi",
    "cardNumber": "012345678",
    "tier": "gold",
}
HE_PROFILE = {**EN_PROFILE, "firstName": "עידו", "lastName": "פרלמוטר", "gender": "male"}


def _h(pairs: list[tuple[str, str]], phase: str = "collect") -> list[dict]:
    out = []
    for user, assistant in pairs:
        out.append({"role": "user", "content": user, "phase": phase})
        out.append({"role": "assistant", "content": assistant, "phase": phase})
    return out


EN_HISTORY = _h(
    [
        ("Hi, my name is Dana Rosenfeld, female, age 40", "Thanks Dana! What is your ID number?"),
        (
            "ID 123456789",
            "That ID number is not valid - an Israeli ID has 9 digits with a valid check digit. Could you check it?",
        ),
        (
            "sorry, ID 000000018 and I'm actually 41",
            "Got it. Which HMO are you with, what is your card number and your membership tier?",
        ),
        (
            "Maccabi gold, card 012345678",
            "Thank you! Please review the summary of your details and confirm, or tell me what to correct.",
        ),
    ]
)
HE_HISTORY = _h(
    [
        ("שלום, קוראים לי עידו פרלמוטר, זכר, בן 40", "תודה עידו! מה מספר תעודת הזהות שלך?"),
        ("ת.ז 123456789", "מספר תעודת הזהות אינו תקין - 9 ספרות עם ספרת ביקורת תקינה. אפשר לבדוק שוב?"),
        ("סליחה, ת.ז 000000018 ואני בעצם בן 41", "מעולה. באיזו קופת חולים אתה, מה מספר הכרטיס ובאיזה מסלול?"),
        ("מכבי זהב, מספר כרטיס 012345678", "תודה! אנא עבור על סיכום הפרטים ואשר, או כתוב מה לתקן."),
    ]
)


def review_state(locale: str) -> dict:
    return {
        "phase": "review",
        "profile": dict(EN_PROFILE if locale == "en" else HE_PROFILE),
        "history": copy.deepcopy(EN_HISTORY if locale == "en" else HE_HISTORY),
        "profileRevision": 6,
        "review": {"revision": 6},
        "confirmation": None,
    }


def collect_state(locale: str, profile: dict, history: list[tuple[str, str]]) -> dict:
    empty = {f: None if f in ("gender", "age", "hmo", "tier") else "" for f in FIELDS}
    return {
        "phase": "collect",
        "profile": {**empty, **profile},
        "history": _h(history),
        "profileRevision": len(profile),
        "review": None,
        "confirmation": None,
    }


CORRECTIONS = {
    "en": {
        "firstName": ("Actually my first name is Yarden", "Yarden"),
        "lastName": ("My last name is actually Shalev", "Shalev"),
        "idNumber": ("Sorry, my ID number is 000000026", "000000026"),
        "gender": ("Correction: I'm male", "male"),
        "age": ("Actually I'm 42", 42),
        "hmo": ("Sorry, my HMO is Clalit", "clalit"),
        "cardNumber": ("My card number is actually 111222333", "111222333"),
        "tier": ("My tier is actually silver", "silver"),
    },
    "he": {
        "firstName": ("בעצם השם הפרטי שלי הוא ענבל", "ענבל"),
        "lastName": ("שם המשפחה שלי בעצם ברזילי", "ברזילי"),
        "idNumber": ("סליחה, מספר תעודת הזהות שלי הוא 000000026", "000000026"),
        "gender": ("תיקון: אני אישה", "female"),
        "age": ("בעצם אני בן 42", 42),
        "hmo": ("סליחה, אני בכללית", "clalit"),
        "cardNumber": ("מספר הכרטיס שלי הוא 111222333", "111222333"),
        "tier": ("המסלול שלי הוא כסף", "silver"),
    },
}

CASES: list[dict] = []
for _loc, _items in CORRECTIONS.items():
    for _field, (_msg, _value) in _items.items():
        CASES.append(
            {
                "id": f"{_loc}_review_correct_{_field}",
                "kind": "review_correction",
                "locale": _loc,
                "state": review_state(_loc),
                "turns": [_msg],
                "expect": {_field: _value},
                "expect_phase": "review",
            }
        )

_EN_PARTIAL = {"firstName": "Dana", "lastName": "Rosenfeld", "gender": "female", "age": 41}
_HE_PARTIAL = {"firstName": "עידו", "lastName": "פרלמוטר", "gender": "male", "age": 41}
CASES += [
    {
        "id": "en_unlabeled_id_then_card",
        "kind": "unlabeled",
        "locale": "en",
        "state": collect_state(
            "en",
            _EN_PARTIAL,
            [("Hi, I'm Dana Rosenfeld, female, 41", "Thanks! What are your ID number and HMO card number?")],
        ),
        "turns": ["000000018 012345678"],
        "expect": {"idNumber": "000000018", "cardNumber": "012345678"},
    },
    {
        "id": "en_unlabeled_card_then_id",
        "kind": "unlabeled",
        "locale": "en",
        "state": collect_state(
            "en",
            _EN_PARTIAL,
            [
                (
                    "Hi, I'm Dana Rosenfeld, female, 41",
                    "Thanks! What are your HMO card number and your ID number?",
                )
            ],
        ),
        "turns": ["012345678 000000018"],
        "expect": {"idNumber": "000000018", "cardNumber": "012345678"},
    },
    {
        "id": "he_unlabeled_id_then_card",
        "kind": "unlabeled",
        "locale": "he",
        "state": collect_state(
            "he",
            _HE_PARTIAL,
            [("שלום, אני עידו פרלמוטר, זכר, בן 41", "תודה! מה מספר תעודת הזהות שלך ומה מספר כרטיס הקופה?")],
        ),
        "turns": ["000000018, 012345678"],
        "expect": {"idNumber": "000000018", "cardNumber": "012345678"},
    },
    {
        "id": "he_unlabeled_age_hmo_tier",
        "kind": "unlabeled",
        "locale": "he",
        "state": collect_state(
            "he",
            {"firstName": "עידו", "lastName": "פרלמוטר", "gender": "male", "idNumber": "000000018"},
            [("קוראים לי עידו פרלמוטר, זכר, ת.ז 000000018", "תודה! בן כמה אתה, ובאיזו קופת חולים ומסלול?")],
        ),
        "turns": ["41, מכבי זהב"],
        "expect": {"age": 41, "hmo": "maccabi", "tier": "gold"},
    },
    {
        "id": "en_unlabeled_names",
        "kind": "unlabeled",
        "locale": "en",
        "state": collect_state("en", {}, [("Hi", "Hello! What is your first name and last name?")]),
        "turns": ["Dana Rosenfeld"],
        "expect": {"firstName": "Dana", "lastName": "Rosenfeld"},
    },
    {
        "id": "he_unlabeled_names",
        "kind": "unlabeled",
        "locale": "he",
        "state": collect_state("he", {}, [("שלום", "שלום! מה השם הפרטי ושם המשפחה שלך?")]),
        "turns": ["עידו פרלמוטר"],
        "expect": {"firstName": "עידו", "lastName": "פרלמוטר"},
    },
    {
        "id": "en_unlabeled_age",
        "kind": "unlabeled",
        "locale": "en",
        "state": collect_state(
            "en",
            {"firstName": "Dana", "lastName": "Rosenfeld", "gender": "female"},
            [("I'm Dana Rosenfeld, female", "Nice to meet you! How old are you?")],
        ),
        "turns": ["41"],
        "expect": {"age": 41},
    },
    {
        "id": "en_revert_guard",
        "kind": "revert",
        "locale": "en",
        "state": review_state("en"),
        "turns": ["Actually I'm 42", "Also my HMO is Clalit"],
        "expect": {"age": 42, "hmo": "clalit"},
        "expect_phase": "review",
    },
    {
        "id": "he_revert_guard",
        "kind": "revert",
        "locale": "he",
        "state": review_state("he"),
        "turns": ["בעצם אני בן 42", "וגם אני בכללית"],
        "expect": {"age": 42, "hmo": "clalit"},
        "expect_phase": "review",
    },
]

JARGON_RE = re.compile(
    r"\[\[|\b0\s*(?:digits?)\b|0\s*ספרות|reference_digits|expected_digits|reason_code|stale_invalid|"
    r"reference_required|wrong_reference_kind|not_9_digits|checksum_failed|out_of_range",
    re.IGNORECASE,
)


def score(case: dict, final_state: dict | None, replies: list[str], error: str | None) -> dict:
    """Outcome codes only: which expected fields are right, which other fields were preserved, phase, jargon."""
    prof = (final_state or {}).get("profile", {})
    base = case["state"]["profile"]
    wrong = sorted(f for f, v in case["expect"].items() if prof.get(f) != v)
    changed = sorted(f for f in FIELDS if f not in case["expect"] and prof.get(f) != base.get(f))
    if case["kind"] == "unlabeled":
        changed = sorted(f for f in changed if base.get(f) not in (None, ""))  # filling empty fields is fine
    phase_ok = (final_state or {}).get("phase") == case.get("expect_phase", (final_state or {}).get("phase"))
    jargon = sum(1 for r in replies if JARGON_RE.search(r or ""))
    return {
        "case": case["id"],
        "kind": case["kind"],
        "locale": case["locale"],
        "expected_fields": len(case["expect"]),
        "wrong_or_missing_fields": wrong,
        "unexpectedly_changed_fields": changed,
        "phase_ok": phase_ok,
        "replies_with_internal_jargon": jargon,
        "error": error,
        "passed": not wrong and not changed and phase_ok and not jargon and error is None,
    }
