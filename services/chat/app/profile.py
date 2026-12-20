"""Deterministic profile normalization/validation. The LLM proposes; this code decides."""

from __future__ import annotations

import re
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass

from shared.contracts.chat import Profile
from shared.privacy.israeli_id import is_valid_israeli_id

# The assignment asks for "a valid 9-digit number": by default any 9 digits are accepted. With
# CHAT_STRICT_ID_CHECKSUM=true the Israeli check digit is enforced as well. Set per request by the orchestrator.
STRICT_ID_CHECKSUM: ContextVar[bool] = ContextVar("strict_id_checksum", default=False)

FIELDS = ["firstName", "lastName", "idNumber", "gender", "age", "hmo", "cardNumber", "tier"]

HMO_SYNONYMS = {
    "maccabi": "maccabi",
    "makabi": "maccabi",
    "מכבי": "maccabi",
    "מכבי שירותי בריאות": "maccabi",
    "meuhedet": "meuhedet",
    "meuchedet": "meuhedet",
    "meuhedeth": "meuhedet",
    "מאוחדת": "meuhedet",
    "קופת חולים מאוחדת": "meuhedet",
    "clalit": "clalit",
    "klalit": "clalit",
    "כללית": "clalit",
    "שירותי בריאות כללית": "clalit",
}
TIER_SYNONYMS = {
    "gold": "gold",
    "זהב": "gold",
    "silver": "silver",
    "כסף": "silver",
    "bronze": "bronze",
    "ארד": "bronze",
    "brass": "bronze",
}
GENDER_SYNONYMS = {
    "male": "male",
    "man": "male",
    "m": "male",
    "זכר": "male",
    "גבר": "male",
    "female": "female",
    "woman": "female",
    "f": "female",
    "נקבה": "female",
    "אישה": "female",
    "אשה": "female",
    "other": "other",
    "אחר": "other",
    "non-binary": "other",
    "nonbinary": "other",
}

NAME_RE = re.compile(r"^[A-Za-z֐-׿][A-Za-z֐-׿'׳\- ]{0,79}$")


@dataclass(frozen=True)
class FieldCheck:
    value: object | None
    reason: str | None  # None == valid


def _clean(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"\s+", " ", s).strip()


def _enum(value: str, table: dict[str, str]) -> str | None:
    v = _clean(value).lower().strip(".")
    if v in table:
        return table[v]
    for prefix in ("ב", "ה", "ל", "ו"):  # Hebrew prefixes: "במכבי"
        if v.startswith(prefix) and v[1:] in table:
            return table[v[1:]]
    return None


def check_name(value: str) -> FieldCheck:
    v = _clean(value)
    if not v:
        return FieldCheck(None, "empty")
    if any(c.isdigit() for c in v):
        return FieldCheck(None, "contains_digits")
    if not NAME_RE.match(v):
        return FieldCheck(None, "invalid_characters")
    return FieldCheck(v, None)


def check_id(value: str) -> FieldCheck:
    v = re.sub(r"[\s\-]", "", _clean(value))
    if not v.isdigit():
        return FieldCheck(None, "not_digits")
    if len(v) != 9:
        return FieldCheck(None, "not_9_digits")
    if STRICT_ID_CHECKSUM.get() and not is_valid_israeli_id(v):
        return FieldCheck(None, "checksum_failed")
    return FieldCheck(v, None)


def check_card(value: str) -> FieldCheck:
    v = re.sub(r"[\s\-]", "", _clean(value))
    if not v.isdigit():
        return FieldCheck(None, "not_digits")
    if len(v) != 9:
        return FieldCheck(None, "not_9_digits")
    return FieldCheck(v, None)


def check_age(value: object) -> FieldCheck:
    if isinstance(value, bool):
        return FieldCheck(None, "not_integer")
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and re.fullmatch(r"\d{1,3}", _clean(value)):
        n = int(_clean(value))
    else:
        return FieldCheck(None, "not_integer")
    if not 0 <= n <= 120:
        return FieldCheck(None, "out_of_range")
    return FieldCheck(n, None)


def check_enum(field: str, value: str) -> FieldCheck:
    table = {"hmo": HMO_SYNONYMS, "tier": TIER_SYNONYMS, "gender": GENDER_SYNONYMS}[field]
    norm = _enum(value, table)
    return FieldCheck(norm, None) if norm else FieldCheck(None, "unsupported_value")


def check_field(field: str, value: object) -> FieldCheck:
    if field in ("firstName", "lastName"):
        return check_name(str(value))
    if field == "idNumber":
        return check_id(str(value))
    if field == "cardNumber":
        return check_card(str(value))
    if field == "age":
        return check_age(value)
    if field in ("hmo", "tier", "gender"):
        return check_enum(field, str(value))
    return FieldCheck(None, "unknown_field")


def field_status(profile: Profile) -> dict[str, str]:
    """valid | missing | invalid for each field (re-validates untrusted client state)."""
    out: dict[str, str] = {}
    for f in FIELDS:
        v = getattr(profile, f)
        if v is None or v == "":
            out[f] = "missing"
        else:
            out[f] = "valid" if check_field(f, v).reason is None else "invalid"
    return out


def is_complete(profile: Profile) -> bool:
    return all(s == "valid" for s in field_status(profile).values())


AFFIRMATIONS = {
    "yes",
    "y",
    "yep",
    "yeah",
    "correct",
    "confirm",
    "confirmed",
    "approve",
    "approved",
    "right",
    "ok",
    "okay",
    "all good",
    "looks good",
    "that's correct",
    "it's correct",
    "כן",
    "נכון",
    "מאשר",
    "מאשרת",
    "מאושר",
    "אישור",
    "הכל נכון",
    "הכול נכון",
    "כן נכון",
    "כן, נכון",
    "בסדר",
    "מדויק",
    "אני מאשר",
    "אני מאשרת",
    "כן אני מאשר",
    "כן אני מאשרת",
    "yes correct",
    "yes, correct",
    "yes it is correct",
    "yes, confirm",
}
NEGATIONS = {
    "no",
    "not",
    "wrong",
    "change",
    "fix",
    "incorrect",
    "לא",
    "טעות",
    "שגוי",
    "לתקן",
    "תקן",
    "תשנה",
    "לשנות",
}


def is_explicit_affirmation(message: str) -> bool:
    """Deterministic check that the user's raw message is an explicit approval without corrections."""
    m = _clean(message).lower().strip(" .!")
    if not m or len(m) > 60 or any(c.isdigit() for c in m):
        return False
    words = set(re.findall(r"[\w']+", m))
    if words & NEGATIONS:
        return False
    if m in AFFIRMATIONS:
        return True
    return (
        bool(words & {"yes", "correct", "confirm", "approve", "כן", "נכון", "מאשר", "מאשרת"})
        and len(words) <= 6
    )
