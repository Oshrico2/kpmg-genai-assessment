"""Stateless chat turn handling.

Each request carries the full browser-owned state. Nothing is stored between requests: the RefMap, sanitized
messages and tool context exist only for the duration of ``handle``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from pathlib import Path
from typing import Any

from services.chat.app import profile as pv
from services.chat.app.config import ChatSettings
from services.chat.app.rag import Hit, KnowledgeIndex
from services.chat.app.tools import (
    COLLECT_TOOLS,
    QA_TOOLS,
    ToolProtocolError,
    TurnContext,
    confirm_state,
    execute_collect_tool,
)
from shared.contracts.chat import (
    MAX_HISTORY,
    ChatRequest,
    ChatResponse,
    ChatState,
    HistoryItem,
    PresentationEvent,
    Profile,
    SourceRef,
)
from shared.contracts.errors import ErrorCode, ServiceError
from shared.contracts.gateway import (
    EmbeddingPurpose,
    EmbeddingRequest,
    GatewayChatRequest,
    Message,
    Purpose,
    RouteHint,
)
from shared.gateway_client import GatewayClient
from shared.observability.context import current_request_id
from shared.observability.logging import log_event
from shared.observability.metrics import MetricsStore
from shared.privacy import guard
from shared.privacy.israeli_id import is_valid_israeli_id
from shared.privacy.refs import TOKEN_RE, RefMap, UnknownRefError
from shared.privacy.text_sanitizer import (
    ASSISTANT_COLLECT_POLICY,
    COLLECT_POLICY,
    QA_POLICY,
    mask_known_values,
    sanitize_text,
)
from shared.privacy.vocabulary import FUNCTION_WORDS_EN, FUNCTION_WORDS_HE, MEDICAL_TERMS_EN, get_vocabulary

logger = logging.getLogger("chat")
PROMPTS = Path(__file__).parent / "prompts"
COLLECT_PROMPT_VERSION = "collect_user_v6"
QA_PROMPT_VERSION = "qa_v4"
MAX_COLLECT_ROUNDS = 4
MAX_QA_ROUNDS = 2
MAX_CATEGORY_SIBLINGS = 8
NUM_RE = re.compile(r"\d+(?:[.,]\d+)?%?")
LIST_ORDINAL_RE = re.compile(r"(?m)^[ \t]*\d{1,2}[.)][ \t]+")
# a reference optionally followed by a digit-count unit ("[[D1_x]] digits", "[[D1_x]]-digit", "[[D1_x]] ספרות")
RESTORE_RE = re.compile(
    TOKEN_RE.pattern + r"(?P<unit>(?:\s*[-‐־]\s*|\s+)(?:digits?|ספרות)(?![\w]))?", re.IGNORECASE
)

TEXT = {
    "en": {
        "confirmed": "Thank you — your details are confirmed. You can now ask about medical services in your plan.",
        "stale_review": "Your details changed since the summary was shown. Please review the updated summary.",
        "rephrase": "Sorry, I could not process that. Could you rephrase?",
        "fallback_intro": "I could not verify a direct answer. The closest entries in the knowledge base for your "
        "plan are (benefit terms quoted from the Hebrew source):",
        "no_info": "I could not find this in the knowledge base for your plan ({hmo}, {tier}).",
        "filtered_qa": "I can't help with that request. I can answer questions about the medical services in your "
        "own plan.",
        "filtered_collect": "I can't help with that request. Please tell me your details in your own words and we "
        "will continue from where we stopped.",
        "reconfirm": "Please review and confirm your details again before we continue.",
    },
    "he": {
        "confirmed": "תודה — הפרטים אושרו. אפשר לשאול עכשיו על שירותים רפואיים במסלול שלך.",
        "stale_review": "הפרטים השתנו מאז שהוצג הסיכום. אנא עברו על הסיכום המעודכן.",
        "rephrase": "מצטער, לא הצלחתי לעבד את ההודעה. אפשר לנסח מחדש?",
        "fallback_intro": "לא הצלחתי לאמת תשובה ישירה. אלה הרשומות הקרובות ביותר בבסיס הידע עבור המסלול שלך:",
        "no_info": "לא מצאתי מידע על כך בבסיס הידע עבור המסלול שלך ({hmo}, {tier}).",
        "filtered_qa": "אין באפשרותי לסייע בבקשה הזו. אפשר לשאול אותי על השירותים הרפואיים במסלול שלך.",
        "filtered_collect": "אין באפשרותי לסייע בבקשה הזו. אפשר לכתוב לי את הפרטים במילים שלך ונמשיך מאותה נקודה.",
        "reconfirm": "אנא עברו שוב על הפרטים ואשרו אותם לפני שנמשיך.",
    },
}


ID_CUES = {"id", "ת.ז", "תז", 'ת"ז', "ת״ז", "זהות", "תעודת", "teudat", "identity"}
CARD_CUES = {"card", "כרטיס"}
AGE_CUES_BEFORE = {
    "age",
    "aged",
    "turning",
    "turned",
    "גיל",
    "גילי",
    "גילו",
    "גילה",
    "בן",
    "בת",
    "i'm",
    "im",
    "am",
}
AGE_CUES_AFTER = {"years", "year", "yrs", "yo", "y/o", "old", "שנים", "שנה"}
TIER_CUES = {"tier", "plan", "level", "membership", "מסלול", "רמת", "ביטוח"}
GENDER_WORDS = {"male", "female", "man", "woman", "זכר", "נקבה", "גבר", "אישה", "אשה"}
NEGATIONS = {"not", "no", "isn't", "never", "לא", "אינני", "איני", "אינו"}
FIRST_NAME_CUES = [("first", "name"), ("given", "name"), ("שם", "פרטי"), ("השם", "הפרטי")]
LAST_NAME_CUES = [("last", "name"), ("surname",), ("family", "name"), ("שם", "משפחה"), ("שם", "המשפחה")]
FULL_NAME_CUES = [("name", "is"), ("name's",), ("שמי",), ("קוראים", "לי"), ("השם", "שלי"), ("full", "name")]
# words that may surround a bare answer without making it ambiguous
FILLER = {
    "i'm",
    "im",
    "i",
    "am",
    "my",
    "it's",
    "its",
    "it",
    "is",
    "and",
    "sure",
    "ok",
    "okay",
    "yes",
    "hi",
    "hello",
    "thanks",
    "the",
    "number",
    "אני",
    "זה",
    "שלי",
    "הוא",
    "היא",
    "ו",
    "כן",
    "בטח",
    "שלום",
    "היי",
    "תודה",
    "מספר",
}
HEB_PREFIXES = "והבלמשכ"
HE = r"֐-׿"
# Field names in the assistant's own question, in priority order (an earlier match consumes its span, so "HMO card
# number" is the card, not the HMO).
FIELD_PATTERNS: list[tuple[tuple[str, ...], re.Pattern[str]]] = [
    (
        ("cardNumber",),
        re.compile(
            rf"(?:hmo\s+|membership\s+)?card(?:\s+number)?|membership\s+number|(?:מספר\s+)?(?<![{HE}])[הו]?כרטיס(?:\s+(?:ה?קופה|קופת\s+(?:ה)?חולים|ה?חבר))?|מספר\s+חבר",
            re.I,
        ),
    ),
    (
        ("idNumber",),
        re.compile(
            rf"\bid\b(?:\s+number)?|identity\s+number|teudat\s+zehut|תעודת\s+ה?זהות|(?<![{HE}])ת[.\"״]?ז(?![{HE}])|מספר\s+ה?זהות",
            re.I,
        ),
    ),
    (("firstName",), re.compile(r"first\s+name|given\s+name|שם\s+ה?פרטי|שמך\s+הפרטי", re.I)),
    (("lastName",), re.compile(r"last\s+name|surname|family\s+name|שם\s+ה?משפחה", re.I)),
    (
        ("firstName", "lastName"),
        re.compile(
            rf"full\s+name|\bname\b|שם\s+(?:ה)?מלא|(?<![{HE}])שמך(?![{HE}])|השם\s+שלך|(?<![{HE}])ו?שם(?![{HE}])",
            re.I,
        ),
    ),
    (
        ("tier",),
        re.compile(
            rf"\btier\b|insurance\s+plan|membership\s+level|\bplan\b|(?<![{HE}])[הוב]?מסלול|רמת\s+ה?ביטוח",
            re.I,
        ),
    ),
    (
        ("hmo",),
        re.compile(
            rf"\bhmo\b|health\s+(?:fund|maintenance|insurer)|קופת\s+ה?חולים|(?<![{HE}])[הובל]?קופה(?![{HE}])",
            re.I,
        ),
    ),
    (
        ("age",),
        re.compile(
            rf"\bage\b|how\s+old|years\s+old|(?<![{HE}])[הובל]?גיל(?:ך|כם|ו|ה|י)?(?![{HE}])"
            rf"|(?:בן|בת)(?:/(?:בן|בת))?\s+כמה|כמה\s+(?:את|אתה|אתם|את/ה)\s+(?:בן|בת)",
            re.I,
        ),
    ),
    (
        ("gender",),
        re.compile(rf"\bgender\b|\bsex\b|(?<![{HE}])[הובל]?מין(?![{HE}])|(?<![{HE}])[הובל]?מגדר", re.I),
    ),
]


REQUEST_RE = re.compile(
    r"\b(?:please|tell\s+me|let\s+me\s+know|(?:i\s+)?(?:still\s+)?need|share|provide|send|enter|type)\b"
    r"|(?<![֐-׿])(?:אנא|בבקשה|אשמח|צריך|צריכה|ספר(?:י|ו)?|שלח(?:י|ו)?|כתב(?:י|ו)|הזן|הזיני)(?![֐-׿])",
    re.I,
)


def pending_fields(state: ChatState) -> list[str]:
    """Fields the assistant's previous message asked for, in the order it asked (value-free, computed in code).

    Used to resolve unlabeled answers ("000000018 012345678" after "your ID and card number?"). Question sentences
    win over statements ("I saved your ID. What is your age?" -> age). During collection only fields that are not
    yet valid count; during review a question may ask for a correction of a valid field."""
    last = next(
        (
            h.content
            for h in reversed(state.history)
            if h.role == "assistant" and h.phase in ("collect", "review")
        ),
        "",
    )
    if not last:
        return []
    sentences = re.split(r"(?<=[!?\n])|(?<=\.)(?=\s|$)", last)
    # questions and explicit requests ("Please tell me your age.") count; acknowledgements ("I saved your ID.") do not
    asks = [x for x in sentences if "?" in x or REQUEST_RE.search(x)]
    text = " ".join(asks or sentences)
    hits: list[tuple[int, str]] = []
    for fields, pattern in FIELD_PATTERNS:
        for m in pattern.finditer(text):
            hits.extend((m.start() + i, f) for i, f in enumerate(fields))
        text = pattern.sub(lambda m: " " * len(m.group(0)), text)
    status = pv.field_status(state.profile)
    out: list[str] = []
    for _, f in sorted(hits):
        if f in out:
            continue
        if state.phase == "collect" and status[f] == "valid":
            continue
        out.append(f)
    return out


def _plain(word: str) -> str:
    return word.lower().strip(".'\"״׳-־")


def _is_cue(word: str, cues: set[str]) -> bool:
    """Cue match that tolerates up to two Hebrew prefix letters ("הזהות", "לגיל", "והכרטיס")."""
    w = _plain(word)
    for _ in range(3):
        if w in cues or (w.endswith("ת.ז") and "ת.ז" in cues):
            return True
        if len(w) > 2 and w[0] in HEB_PREFIXES:
            w = w[1:]
        else:
            return False
    return False


def unapplied_user_values(
    current: str,
    refmap: RefMap,
    state: ChatState,
    pending: list[str] | None = None,
    order_map: dict[str, str] | None = None,
    baseline: Profile | None = None,
    order_assumed: set[str] | None = None,
) -> str | None:
    """Deterministic validation after a collection turn.

    ``baseline`` is the profile at the START of the turn: what the user's message answers is judged against it (the
    model may already have stored a wrong mapping this turn, e.g. both names as the last name); whether a value is
    still unstored is judged against the current profile.

    Detects values the user gave in the latest (sanitized) message that pass validation but were NOT stored:
    - labelled values: HMO / tier / gender words, an age with an age cue, ID / card with their cue, names after a name
      cue ("my name is", "שם משפחה");
    - unlabelled answers to the assistant's previous question (``pending``), mapped in the order asked and by type
      (9 digits -> ID/card, 1-3 digits -> age, word references -> names), only when the mapping is unambiguous.
    Skips negated mentions ("not Maccabi") and fields with conflicting values. Returns a value-free note (normalized
    enum names and opaque references only) listing every such field, or None."""
    pending = pending or []
    text = current.split("\n(references:", 1)[0]  # the user's own text only, never the inline legend
    text = TOKEN_RE.sub(lambda m: f" {m.group(0)} ", text)  # "ל-[[D1]]" -> "ל- [[D1]]"
    words = re.findall(r"\[\[[WDET]\d+_[a-z0-9]{4}\]\]|[^\s,;:!?()]+", text)
    found: dict[str, set[str]] = {}
    labelled: set[str] = set()  # tokens claimed by a cue
    unlabelled9: list[str] = []
    unlabelled_small: list[str] = []
    ambiguous9: list[str] = []
    word_refs: list[str] = []
    other_words = 0

    def is_tok(i: int) -> bool:
        return TOKEN_RE.fullmatch(words[i]) is not None

    def negated(i: int) -> bool:  # only the immediately preceding word ("not maccabi", "לא מכבי")
        return i > 0 and _plain(words[i - 1]) in NEGATIONS

    def near(i: int, cues: set[str], before: int, after: int) -> bool:
        idx = [*range(max(0, i - before), i), *range(i + 1, min(len(words), i + 1 + after))]
        return any(_is_cue(words[j], cues) for j in idx)

    def cue_before(
        i: int, cues: set[str], span: int
    ) -> bool:  # nearest words before, never across a reference
        for back in range(1, span + 1):
            if i - back < 0 or is_tok(i - back):
                return False
            if _is_cue(words[i - back], cues):
                return True
        return False

    def word_run(i: int) -> list[str]:
        run = []
        while i < len(words) and is_tok(i) and refmap.get(words[i]).kind.value == "W" and len(run) < 3:
            run.append(words[i])
            i += 1
        return run

    i = 0
    while i < len(words):
        w = words[i]
        if is_tok(i):
            if w not in refmap:
                i += 1
                continue
            entry = refmap.get(w)
            if entry.kind.value == "W":
                # names after an explicit cue ("my last name is X", "שם המשפחה שלי הוא X", "קוראים לי X Y")
                prev: list[str] = []
                for back in range(1, 6):
                    if i - back < 0 or is_tok(i - back):
                        break
                    prev.insert(0, _plain(words[i - back]))
                core = list(prev)
                while core and core[-1] in {"is", "הוא", "היא", "שלי", "my", "actually", "בעצם"}:
                    core.pop()

                def ends(seq: list[str], cues: list[tuple[str, ...]]) -> bool:
                    return any(len(seq) >= len(c) and tuple(seq[-len(c) :]) == c for c in cues)

                cue_field = None
                if ends(core, LAST_NAME_CUES):
                    cue_field = "lastName"
                elif ends(core, FIRST_NAME_CUES):
                    cue_field = "firstName"
                elif ends(core, FULL_NAME_CUES) or ends(prev, FULL_NAME_CUES):
                    cue_field = "full"
                run = word_run(i)
                if cue_field == "full" and len(run) >= 2:
                    found.setdefault("firstName", set()).add(run[0])
                    found.setdefault("lastName", set()).add(" ".join(run[1:]))
                elif cue_field == "full":
                    found.setdefault("firstName", set()).add(run[0])
                elif cue_field:
                    found.setdefault(cue_field, set()).add(" ".join(run))
                else:
                    word_refs.extend(run)
                labelled.update(run if cue_field else [])
                i += len(run)
                continue
            if entry.kind.value != "D":
                i += 1
                continue
            digits = "".join(c for c in entry.original if c.isdigit())
            field_name = None
            if cue_before(i, CARD_CUES, 6):
                field_name = "cardNumber"
            elif cue_before(i, ID_CUES, 6):
                field_name = "idNumber"
            elif cue_before(i, AGE_CUES_BEFORE, 4) or near(i, AGE_CUES_AFTER, 0, 2):
                field_name = "age"
            # the nearest cue wins when several precede (e.g. "ID ... card [[D]]")
            if field_name in ("cardNumber", "idNumber"):
                for back in range(1, 7):
                    if i - back < 0 or is_tok(i - back):
                        break
                    if _is_cue(words[i - back], CARD_CUES):
                        field_name = "cardNumber"
                        break
                    if _is_cue(words[i - back], ID_CUES):
                        field_name = "idNumber"
                        break
            if field_name:
                labelled.add(w)
                if field_name == "age" and not 1 <= len(digits) <= 3:
                    field_name = None
            if field_name and pv.check_field(field_name, digits).reason is None:
                found.setdefault(field_name, set()).add(w)
            elif not field_name and w not in labelled:
                if len(digits) == 9:
                    unlabelled9.append(w)
                elif 1 <= len(digits) <= 3:
                    unlabelled_small.append(w)
            i += 1
            continue
        lw = _plain(w)
        if negated(i):
            i += 1
            continue
        hmo = pv.check_field("hmo", lw)
        tier = pv.check_field("tier", lw)
        if hmo.reason is None:
            found.setdefault("hmo", set()).add(str(hmo.value))
        elif tier.reason is None and (
            "tier" in pending
            or near(i, TIER_CUES, 3, 3)
            or any(
                pv.check_field("hmo", _plain(words[j])).reason is None
                for j in range(max(0, i - 2), min(len(words), i + 3))
                if j != i
            )
        ):
            found.setdefault("tier", set()).add(str(tier.value))
        elif lw in GENDER_WORDS:
            found.setdefault("gender", set()).add(str(pv.check_field("gender", lw).value))
        elif lw not in FILLER and lw not in NEGATIONS and tier.reason is not None:
            if not any(_is_cue(w, cues) for cues in (ID_CUES, CARD_CUES, AGE_CUES_BEFORE, AGE_CUES_AFTER)):
                other_words += 1
        i += 1

    # Unlabelled answers, resolved by the order of the assistant's previous question (one-to-one only).
    base = baseline or state.profile
    status = pv.field_status(base)
    p9 = [f for f in pending if f in ("idNumber", "cardNumber") and f not in found]
    pairs = list(zip(p9, unlabelled9, strict=False)) if unlabelled9 and len(unlabelled9) == len(p9) else []
    by_order = bool(pairs) and len(pairs) == 2
    # Two unlabelled 9-digit numbers for the ID and the card. Any 9 digits are accepted as an ID, so the order of the
    # answer is only an assumption - but the Israeli check digit is real evidence: when exactly one of the two numbers
    # is a valid ID number, that one is the ID whatever the order (a real ID always passes; a card number passes by
    # chance only 1 time in 10). Without such evidence the asked order is used and flagged, so the assistant reads
    # the assignment back to the user; if the assistant did not ask for both, the user is asked which is which.
    open9 = [f for f in ("idNumber", "cardNumber") if status[f] != "valid" and f not in found]
    both_wanted = set(p9) == {"idNumber", "cardNumber"} or (
        not p9 and state.phase == "collect" and len(open9) == 2
    )
    if len(unlabelled9) == 2 and both_wanted:
        checks = [
            is_valid_israeli_id("".join(c for c in refmap.get(t).original if c.isdigit()))
            for t in unlabelled9
        ]
        if sum(checks) == 1:
            id_tok = unlabelled9[checks.index(True)]
            card_tok = unlabelled9[checks.index(False)]
            pairs, by_order = [("idNumber", id_tok), ("cardNumber", card_tok)], False
        elif not p9:
            pairs = []
            ambiguous9.extend(unlabelled9)
            if order_assumed is not None:  # if the model stores them anyway, it must read the assignment back
                order_assumed.update(unlabelled9)
    # all-or-nothing: if any value fails its field's validation (strict mode: the user answered in a different order
    # and the "ID" fails its checksum), the order is not trustworthy -> leave it to the model
    if pairs and all(
        pv.check_field(f, "".join(c for c in refmap.get(tok).original if c.isdigit())).reason is None
        for f, tok in pairs
    ):
        for f, tok in pairs:
            found.setdefault(f, set()).add(tok)
            if order_map is not None:
                order_map[tok] = f
            if by_order and order_assumed is not None:
                order_assumed.add(tok)
    elif len(unlabelled9) == 1 and not p9 and state.phase == "collect":
        digits = "".join(c for c in refmap.get(unlabelled9[0]).original if c.isdigit())
        gaps = [f for f in ("idNumber", "cardNumber") if status[f] != "valid" and f not in found]
        fits = [f for f in gaps if pv.check_field(f, digits).reason is None]
        if len(fits) == 1:  # only one open 9-digit field accepts it (e.g. not a valid ID -> the card)
            found.setdefault(fits[0], set()).add(unlabelled9[0])
        elif len(fits) == 2:  # could be either: the model must store it from context or ASK - never ignore it
            ambiguous9.append(unlabelled9[0])
    # Age is the only field that takes a 1-3 digit number: a single bare small number answers it when it was asked
    # for, or (collection, message made only of values) when age is the only such field still missing.
    age_open = status["age"] != "valid" and state.phase == "collect" and not other_words
    if len(unlabelled_small) == 1 and "age" not in found and ("age" in pending or age_open):
        if (
            pv.check_age("".join(c for c in refmap.get(unlabelled_small[0]).original if c.isdigit())).reason
            is None
        ):
            found.setdefault("age", set()).add(unlabelled_small[0])
    pn = [f for f in pending if f in ("firstName", "lastName") and f not in found]
    p = base
    words = [refmap.get(t).original.strip() for t in word_refs]
    stored = {v for v in (p.firstName, p.lastName) if v}
    if (
        len(word_refs) == 2
        and not other_words
        and status["lastName"] != "valid"
        and (pn == ["firstName"] or (pn == ["lastName"] and p.firstName.split() == words))
    ):
        # Two names answering "what is your first name?" while the last name is missing are first + last name; the
        # same two words restated when asked for the last name split a first name that wrongly holds both.
        found.setdefault("firstName", set()).add(word_refs[0])
        found.setdefault("lastName", set()).add(word_refs[1])
    elif word_refs and not other_words and pn:
        # a restated stored name ("I'm Dana Levi" after it was saved) is not an answer for another name field
        fresh = [
            t
            for t, w in zip(word_refs, words, strict=True)
            if w not in stored and w not in " ".join(stored).split()
        ]
        if len(pn) == 2 and len(fresh) == 2:
            found.setdefault(pn[0], set()).add(fresh[0])
            found.setdefault(pn[1], set()).add(fresh[1])
        elif len(pn) == 1 and 1 <= len(fresh) <= 2:
            found.setdefault(pn[0], set()).add(" ".join(fresh))

    lines = []
    for field_name in pv.FIELDS:
        values = found.get(field_name)
        if not values or len(values) != 1:
            continue  # absent or conflicting -> leave it to the model
        value = next(iter(values))
        if field_name in ("hmo", "tier", "gender") and getattr(state.profile, field_name) == value:
            continue
        if field_name == "age" and state.profile.age is not None:
            digits = "".join(c for c in refmap.get(value).original if c.isdigit())
            if state.profile.age == int(digits):
                continue
        if field_name in ("idNumber", "cardNumber", "firstName", "lastName"):
            restored = refmap.restore(value)
            if pv.check_field(field_name, restored).value == getattr(state.profile, field_name):
                continue
        lines.append(f"- {field_name}: {value}")
    for tok in ambiguous9:
        if "".join(c for c in refmap.get(tok).original if c.isdigit()) in (
            state.profile.idNumber,
            state.profile.cardNumber,
        ):
            continue  # the model already stored it this turn
        lines.append(
            f"- idNumber or cardNumber: {tok} (an unlabelled 9-digit number; both are still missing). Store it if "
            "the conversation makes clear which one it is; otherwise ask the user whether it is the ID or the card "
            "number - it WAS given, never ask for it as if it was missing"
        )
    if not lines:
        return None
    return (
        "VALIDATION (code): the user's latest message contains these values that are NOT stored in the profile:\n"
        + "\n".join(lines)
        + "\nIf the user is providing or correcting them, call update_user_profile now with ALL of them "
        "(use the exact references / normalized values shown). Unlabelled values were matched to the fields you "
        "asked for, in the order you asked (a bare 1-3 digit number can only be the age; two names answering a "
        "first-name question while the last name is missing are first + last name)."
    )


unapplied_labeled_identifiers = unapplied_user_values  # backwards-compatible name


def _with_inline_legend(
    text: str,
    refmap: RefMap,
    asked: list[str] | None = None,
    missing: list[str] | None = None,
    id_card: dict[str, str] | None = None,
    assumed: bool = False,
) -> str:
    """Append a value-free note right after the message: which digit references have how many digits, and (latest
    message only) which fields the assistant's previous question asked for, in order, and which fields are still
    missing right now (computed in code, so the model never tracks completeness from older turns' wording)."""
    notes = []
    for tok in dict.fromkeys(m.group(0) for m in TOKEN_RE.finditer(text)):
        entry = refmap.get(tok)
        if entry.kind.value == "D":
            notes.append(f"{tok}={sum(c.isdigit() for c in entry.original)} digits")
    extra = []
    if asked and notes:
        extra.append(f"your previous question asked for, in order: {', '.join(asked)}")
    if missing is not None:
        extra.append(f"fields still missing before this message: {', '.join(missing) or 'none'}")
    if id_card and not assumed:
        # value-free: which bare 9-digit reference is which, decided in code by the ID check digit
        mapping = ", ".join(f"{tok} is the {f}" for tok, f in id_card.items())
        extra.append(
            f"checked in code by the ID check digit: {mapping} - use exactly this mapping even if it differs from "
            "the order you asked"
        )
    if not notes and not extra:
        return text
    return text + f"\n(references: {', '.join(notes) or 'none'}{''.join('; ' + e for e in extra)})"


# Follow-up markers: "ומה לגבי ...", "וכמה ...", "וגם", "and what about ...", "what about ...", pronouns ("it", "זה").
FOLLOW_UP_RE = re.compile(
    rf"^\s*(?:ו(?=[{HE}])|גם\b|and\b|what\s+about\b|how\s+about\b|also\b)"
    rf"|(?<![{HE}\w])(?:it|that|this|those|them|there|זה|זו|זאת|הזה|הזאת|אלה|אותו|אותה|בזה|לזה|עליו|עליה)(?![{HE}\w])",
    re.IGNORECASE,
)
FOLLOW_UP_MAX_WORDS = 8
# conversational lead-ins that carry no retrieval meaning ("and what about X?" -> "X?", "ומה לגבי X?" -> "X?")
FOLLOW_UP_LEAD_RE = re.compile(
    r"^\s*(?:(?:and\s+|so\s+)?(?:what|how)\s+about\s+|and\s+(?:also\s+)?|also\s+|"
    r"ו?מה\s+(?:לגבי|עם|בנוגע\s+ל|בקשר\s+ל)\s*|וגם\s+|גם\s+)",
    re.IGNORECASE,
)
# question / intent words that carry no topic of their own (never decide on- vs off-topic)
GENERIC_QUESTION_WORDS = (
    FUNCTION_WORDS_EN
    | FUNCTION_WORDS_HE
    | frozenset(
        """
    what about how many much which when where who why does do did can could would will is are was the a an and or
    for my me i to of in on at with it that this those them there get gets receive entitled covered cover coverage
    tier plan level phone number contact price cost costs also too please tell know discount percent treatments
    include includes included including every year years yearly annual month monthly limit limits maximum often
    long again more only available need needs referral approval wait waiting condition conditions still same
    מה מי איך כמה האם מתי איפה למה לגבי בנוגע עם על של גם יש אין לי שלי אני זה זו זאת הזה הזאת מגיע מגיעים מגיעה
    מקבל מקבלים מקבלת עולה עולים מחיר טלפון מספר בבקשה תודה אפשר רוצה לדעת ספר אותו אותה בזה לזה עליו עליה הנחה
    כולל כוללת כוללים כל שנה בשנה שנתי חודש בחודש הגבלה מקסימום תנאים תנאי הפניה אישור המתנה עוד רק שוב צריך
    gold silver bronze maccabi meuhedet clalit leumit hmo זהב כסף ארד מסלול מסלולים מכבי מאוחדת כללית לאומית קופה
    טיפול טיפולים שירות שירותים service services כלול כלולה כלולים מכוסה מכוסים מגיעות זכאי זכאית
    """.split()
    )
)


def _topic_words(text: str) -> list[str]:
    """Lower-cased content words: generic question words (also with Hebrew prefixes: "ומה", "וכמה") removed."""
    out = []
    for w in re.findall(rf"[A-Za-z{HE}]+", text.lower()):
        base = w
        for _ in range(2):
            if base in GENERIC_QUESTION_WORDS or len(base) <= 2 or base[0] not in HEB_PREFIXES:
                break
            base = base[1:]
        if len(w) > 1 and w not in GENERIC_QUESTION_WORDS and base not in GENERIC_QUESTION_WORDS:
            out.append(w)
    return out


def _in_vocabulary(word: str, vocabulary: frozenset[str]) -> bool:
    candidates = {word, word.rstrip("s"), word[:-2] if word.endswith("es") else word}
    stripped = word
    for _ in range(2):
        if len(stripped) > 2 and stripped[0] in HEB_PREFIXES:
            stripped = stripped[1:]
            candidates.add(stripped)
    return any(c in vocabulary for c in candidates)


def rewrite_queries(
    question: str, previous_question: str = "", kb_vocabulary: frozenset[str] | None = None
) -> list[str]:
    """Context-aware retrieval queries from SANITIZED text (references removed, so no masked value can leak).

    1. The current question on its own - primary when it names a topic: "ומה לגבי טיפולי שורש?" names its own service
       and must not be drowned by the previous topic (the old "previous + current" single query pushed the root-canal
       record out of the top-K after a question about another service).
    2. For a follow-up (short, or starting with "and / what about / ומה / וגם", or referring with a pronoun) the previous
       question + the current one, so topic-less follow-ups ("וכמה טיפולים?", "and for my tier?") keep the topic.
       Out-of-scope safeguard: when the current question has topic words and NONE of them occurs in the knowledge base
       ("ומה לגבי מזג האוויר מחר?"), no context query is added - the previous topic must not lend it evidence.
    """
    current = re.sub(r"\s+", " ", TOKEN_RE.sub(" ", question)).strip()
    previous = re.sub(r"\s+", " ", TOKEN_RE.sub(" ", previous_question)).strip()
    follow_up = len(current.split()) < FOLLOW_UP_MAX_WORDS or bool(FOLLOW_UP_RE.search(current))
    current = FOLLOW_UP_LEAD_RE.sub("", current).strip() or current  # embed the subject, not the lead-in
    queries = [current] if current else []
    topics = _topic_words(current)
    off_topic = (
        kb_vocabulary is not None
        and bool(topics)
        and not any(_in_vocabulary(w, kb_vocabulary) for w in topics)
    )
    if previous and follow_up and not off_topic:
        contextual = f"{previous} {current}".strip()
        # a question without a topic of its own ("what does it include?", "וכמה טיפולים?") is ABOUT the previous
        # topic: the contextual query leads; a question naming a service keeps its standalone query first
        queries = [contextual, current] if not topics else [current, contextual]
    return queries


def merge_hits(per_query: list[list[Hit]], top_k: int) -> list[Hit]:
    """Merge per-query hits: the primary (standalone) query's top hits are always kept and come FIRST (the service the
    user just named leads the context), then the context query's best new records; at most top_k + 2 sources."""
    if len(per_query) == 1:
        return per_query[0]
    primary, *others = per_query
    keep_primary = max(1, top_k - 1)
    chosen: dict[str, Hit] = {h.record["id"]: h for h in primary[:keep_primary]}
    extra_budget = top_k + 2 - len(chosen)
    pool = sorted(
        [h for hs in others for h in hs] + primary[keep_primary:],
        key=lambda h: (-h.score, h.record["id"]),
    )
    for h in pool:
        if extra_budget <= 0:
            break
        if h.record["id"] not in chosen:
            chosen[h.record["id"]] = h
            extra_budget -= 1
    return list(chosen.values())  # primary hits (by score), then context additions (by score)


PLAN_LABELS = {
    "en": {"maccabi": "Maccabi", "meuhedet": "Meuhedet", "clalit": "Clalit"}
    | {"gold": "Gold", "silver": "Silver", "bronze": "Bronze"},
    "he": {"maccabi": "מכבי", "meuhedet": "מאוחדת", "clalit": "כללית"}
    | {"gold": "זהב", "silver": "כסף", "bronze": "ארד"},
}
LANGUAGE_NAMES = {"en": "English", "he": "Hebrew"}
QA_STATUSES = ("answer", "not_found", "clarify", "other")
HEBREW_WORD_RE = re.compile(r"[\u05d0-\u05ea][\u05d0-\u05ea\"'\u05f3\u05f4-]*")
LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]*")


def text_language(text: str) -> str | None:
    """Dominant language of a text by word count: "he", "en", or None when it has no words or no majority (the
    caller then falls back to the UI language). Words are counted, not letters, so a Hebrew sentence with one
    English term stays Hebrew. Privacy references are ignored (their ids are Latin letters)."""
    plain = TOKEN_RE.sub(" ", text or "")
    he, en = len(HEBREW_WORD_RE.findall(plain)), len(LATIN_WORD_RE.findall(plain))
    if he == en:
        return None
    return "he" if he > en else "en"


def _prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


class ChatOrchestrator:
    def __init__(
        self,
        s: ChatSettings,
        gateway: GatewayClient,
        index: KnowledgeIndex | None,
        metrics: MetricsStore,
        secret: bytes,
    ):
        self.s = s
        self.gateway = gateway
        self.index = index
        self.metrics = metrics
        self.secret = secret
        self.collect_prompt = _prompt(COLLECT_PROMPT_VERSION)
        self.qa_prompt = _prompt(QA_PROMPT_VERSION)
        self.mode = "mock"
        self.gateway_mode: str | None = None  # last mode the Gateway reported (config /ready or any response)
        self.kb_terms = frozenset(index.vocabulary | MEDICAL_TERMS_EN) if index is not None else None

    # ------------------------------------------------------------------ integrity
    def sign(self, state: ChatState) -> str:
        blob = json.dumps({"p": state.profile.model_dump(), "r": state.profileRevision}, sort_keys=True)
        return hmac.new(self.secret, blob.encode(), hashlib.sha256).hexdigest()

    def normalize_state(self, state: ChatState, events: list[PresentationEvent]) -> ChatState:
        """Re-validate untrusted client state; downgrade the phase if its preconditions do not hold."""
        p = state.profile
        for f in pv.FIELDS:
            v = getattr(p, f)
            if v not in (None, "") and pv.check_field(f, v).reason is not None:
                setattr(p, f, None if f in ("gender", "age", "hmo", "tier") else "")
                events.append(PresentationEvent(type="notice", code="invalid_client_value_cleared"))
        complete = pv.is_complete(p)
        if state.phase == "review" and (
            not complete or not state.review or state.review.revision != state.profileRevision
        ):
            state.phase, state.review = "collect", None
        if state.phase == "qa":
            ok = (
                complete
                and state.confirmation is not None
                and state.confirmation.revision == state.profileRevision
                and hmac.compare_digest(state.confirmation.token, self.sign(state))
            )
            if not ok:
                state.phase, state.confirmation, state.review = "collect", None, None
                events.append(PresentationEvent(type="notice", code="confirmation_required"))
        if state.phase != "qa":
            state.confirmation = None
        return state

    # ------------------------------------------------------------------ entry point
    async def handle(self, req: ChatRequest) -> ChatResponse:
        events: list[PresentationEvent] = []
        pv.STRICT_ID_CHECKSUM.set(
            self.s.strict_id_checksum
        )  # request-scoped (each request runs in its own context)
        state = self.normalize_state(req.state.model_copy(deep=True), events)
        locale = req.locale
        sources: list[SourceRef] = []

        if req.event == "confirm":
            reply = self._confirm_button(state, req.reviewRevision, events, locale)
            state.history = self._append(state.history, None, reply, state.phase)
            return self._response(state, reply, sources, events)

        message = (req.message or "").strip()
        if not message:
            raise ServiceError(ErrorCode.VALIDATION_ERROR, "message required")
        phase_at_start = state.phase
        before_turn = state.model_copy(deep=True)
        try:
            if state.phase in ("collect", "review"):
                reply = await self._collect_turn(state, message, locale, events)
            else:
                reply, sources = await self._qa_turn(state, message, locale)
        except ServiceError as exc:
            if exc.code is not ErrorCode.CONTENT_FILTERED:
                raise
            # The provider's content filter refused the request (typically an instruction-override attempt). Decline
            # politely instead of failing the request. The state is returned exactly as it was before the turn: the
            # refused message is NOT added to the history, so it cannot get the following turns refused as well.
            self.metrics.record("content_filter", phase=phase_at_start, mode=self.mode)
            key = "filtered_qa" if phase_at_start == "qa" else "filtered_collect"
            return self._response(before_turn, TEXT[text_language(message) or locale][key], [], [])
        state.history = self._append(state.history, message, reply, phase_at_start)
        log_event(
            logger,
            "chat_turn",
            phase=phase_at_start,
            transition=f"{phase_at_start}->{state.phase}",
            locale=locale,
            history_len=len(state.history),
            rag_results=len(sources),
        )
        return self._response(state, reply, sources, events)

    def _response(self, state, reply, sources, events) -> ChatResponse:
        return ChatResponse(
            requestId=current_request_id(),
            mode=self.mode,
            reply=reply,
            state=state,
            sources=sources,
            events=events,
            fieldStatus=pv.field_status(state.profile),
        )

    @staticmethod
    def _append(history: list[HistoryItem], user: str | None, reply: str, phase: str) -> list[HistoryItem]:
        items = list(history)
        if user:
            items.append(HistoryItem(role="user", content=user[:4000], phase=phase))
        items.append(HistoryItem(role="assistant", content=reply[:4000], phase=phase))
        return items[-MAX_HISTORY:]

    def _confirm_button(self, state: ChatState, review_rev: int | None, events, locale: str) -> str:
        ctx = TurnContext(state=state, refmap=RefMap(), raw_user_message="", user_tokens=set(), events=events)
        if (
            state.phase == "review"
            and state.review is not None
            and review_rev is not None
            and review_rev == state.review.revision == state.profileRevision
            and pv.is_complete(state.profile)
        ):
            confirm_state(state, ctx, self.sign)
            self.metrics.record("tool", tool_name="confirm_button", tool_result="ok", mode=self.mode)
            return TEXT[locale]["confirmed"]
        self.metrics.record("tool", tool_name="confirm_button", tool_result="stale", mode=self.mode)
        if pv.is_complete(state.profile) and state.phase != "qa":
            from shared.contracts.chat import ReviewSnapshot

            state.phase, state.review = "review", ReviewSnapshot(revision=state.profileRevision)
            events.append(PresentationEvent(type="show_review", revision=state.profileRevision))
            return TEXT[locale]["stale_review"]
        return TEXT[locale]["reconfirm"]

    # ------------------------------------------------------------------ collection
    def _known_values(self, state: ChatState) -> list[str]:
        p = state.profile
        return [v for v in (p.firstName, p.lastName, p.idNumber, p.cardNumber) if v]

    async def _collect_turn(self, state: ChatState, message: str, locale: str, events) -> str:
        refmap = RefMap()
        vocab = get_vocabulary(8_000)
        known = self._known_values(state)
        hist_msgs: list[Message] = []
        user_tokens: set[str] = set()
        for i, h in enumerate([h for h in state.history if h.phase in ("collect", "review")][-12:]):
            prov = f"{h.role}:h{i}"
            # the assistant's own earlier messages keep their fixed rule phrases ("9 digits", "0-120") literal
            policy = ASSISTANT_COLLECT_POLICY if h.role == "assistant" else COLLECT_POLICY
            text = sanitize_text(h.content, refmap, vocab, policy=policy, known_values=known, provenance=prov)
            if h.role == "user":
                user_tokens.update(m.group(0) for m in TOKEN_RE.finditer(text))
                text = _with_inline_legend(text, refmap)
            hist_msgs.append(Message(role=h.role, content=text))
        current = sanitize_text(
            message, refmap, vocab, policy=COLLECT_POLICY, known_values=known, provenance="user:cur"
        )
        user_tokens.update(m.group(0) for m in TOKEN_RE.finditer(current))
        pending = pending_fields(state)
        status_now = pv.field_status(state.profile)
        missing_now = [f for f in pv.FIELDS if status_now[f] != "valid"] if state.phase == "collect" else None
        order_map: dict[str, str] = {}
        order_assumed: set[str] = set()
        baseline = state.profile.model_copy()
        # bare answers -> asked fields; bare ID + card numbers by the ID check digit, else by the asked order
        unapplied_user_values(current, refmap, state, pending, order_map, order_assumed=order_assumed)
        current = _with_inline_legend(
            current, refmap, pending, missing_now, id_card=order_map, assumed=bool(order_assumed)
        )

        current_tokens = {m.group(0) for m in TOKEN_RE.finditer(current)}
        ctx = TurnContext(
            state=state,
            refmap=refmap,
            raw_user_message=message,
            user_tokens=user_tokens,
            events=events,
            current_tokens=current_tokens,
            order_map=order_map,
            order_assumed=order_assumed,
        )
        context = {
            "phase": state.phase,
            "locale": locale,
            "field_status": pv.field_status(state.profile),
            "review_shown": state.phase == "review",
            "awaiting_answer_for": pending,
            "ref_legend": refmap.legend(sorted(user_tokens)),
        }
        messages = [
            Message(role="system", content=self.collect_prompt),
            Message(role="system", content="CONTEXT_JSON:" + json.dumps(context, ensure_ascii=False)),
            *hist_msgs,
            Message(role="user", content=current),
        ]
        protocol_errors = 0
        escalated = False
        guard_used = False
        guard_escalated = False
        started_in_review = state.phase == "review"
        masked_known = set(known)
        for round_no in range(MAX_COLLECT_ROUNDS + 2):  # +2 reserved for the deterministic validation guard
            if round_no >= MAX_COLLECT_ROUNDS and not guard_used:
                break
            masked_known = self._remask(messages, refmap, state, masked_known, ctx)
            # CHAT_COLLECT_MODEL=full runs the whole collection on GPT-4o; "mini" starts on GPT-4o mini and
            # escalates only after an objective failure (tool protocol error / unapplied explicit values)
            route = RouteHint(strategy="full_only") if self.s.collect_model == "full" else RouteHint()
            if protocol_errors and not escalated:
                route, escalated = RouteHint(escalate=True, escalation_reason="tool_protocol_error"), True
            elif guard_used and not guard_escalated and not escalated:
                # the default model already missed explicit values once -> the guard round uses the stronger model
                route = RouteHint(escalate=True, escalation_reason="unapplied_user_values")
                guard_escalated = escalated = True
            req = GatewayChatRequest(
                purpose=Purpose.COLLECT_USER,
                messages=messages,
                tools=COLLECT_TOOLS,
                tool_choice="auto",
                max_output_tokens=400,
                route=route,
                prompt_version=COLLECT_PROMPT_VERSION,
            )
            resp = await self._call(req, refmap, state)
            if not resp.tool_calls:
                note = (
                    None
                    if guard_used
                    else unapplied_user_values(current, refmap, state, pending, baseline=baseline)
                )
                if note:
                    # Deterministic validation: a labelled, valid 9-digit identifier in the latest message was not
                    # stored. Give the model ONE more round with the exact finding (it still makes the update).
                    guard_used = True
                    self.metrics.record(
                        "tool", tool_name="validation_guard", tool_result="triggered", mode=self.mode
                    )
                    messages.append(Message(role="assistant", content=resp.content or ""))
                    messages.append(Message(role="system", content=note))
                    continue
                self._ensure_review(state, ctx, started_in_review)
                return self._clean_reply(
                    self._restore_reply(resp.content or TEXT[locale]["rephrase"], refmap)
                )
            messages.append(Message(role="assistant", content=resp.content, tool_calls=resp.tool_calls))
            allowed = {t.name for t in COLLECT_TOOLS}
            for tc in resp.tool_calls[:4]:
                try:
                    if tc.name not in allowed:
                        raise ToolProtocolError("unknown_tool")
                    before = ctx.reference_errors
                    result = execute_collect_tool(tc.name, tc.arguments, ctx, self.sign)
                    if ctx.reference_errors > before:
                        protocol_errors += 1  # wrong reference = objective error a stronger model may fix
                    outcome = (
                        ("invalid_value" if result.get("invalid") else "ok")
                        if result.get("ok")
                        else "rejected"
                    )
                except ToolProtocolError as exc:
                    protocol_errors += 1
                    result, outcome = {"ok": False, "error": str(exc)}, "protocol_error"
                self.metrics.record(
                    "tool", tool_name=tc.name, tool_result=outcome, mode=self.mode, tool_rounds=round_no + 1
                )
                messages.append(
                    Message(role="tool", tool_call_id=tc.id, content=json.dumps(result, ensure_ascii=False))
                )
            for tc in resp.tool_calls[4:]:
                messages.append(
                    Message(
                        role="tool",
                        tool_call_id=tc.id,
                        content=json.dumps({"ok": False, "error": "too_many_calls"}),
                    )
                )
        self._ensure_review(state, ctx, started_in_review)
        return TEXT[locale]["rephrase"]

    def _remask(
        self, messages: list[Message], refmap: RefMap, state: ChatState, masked: set[str], ctx: TurnContext
    ) -> set[str]:
        """Mask profile values stored earlier in THIS request in the messages built before they were known.

        Example: a name that is also an ordinary word ("גיל", "Rose") was accepted literally from the latest message;
        without re-masking the next round would carry it in clear and the egress guard would block the turn."""
        known = set(self._known_values(state))
        new = sorted(known - masked)
        if not new:
            return masked
        for i, m in enumerate(messages):
            if m.role == "system" and not (m.content or "").startswith("CONTEXT_JSON:"):
                continue  # static prompt / code notes
            if m.content:
                prov = "user:cur" if (m.role == "user" and i == len(messages) - 1) else f"{m.role}:remask"
                masked_text = mask_known_values(m.content, refmap, new, prov)
                if masked_text != m.content:
                    toks = {t.group(0) for t in TOKEN_RE.finditer(masked_text)}
                    if m.role == "user":
                        ctx.user_tokens.update(toks)
                    m.content = masked_text
            for tc in m.tool_calls or []:
                tc.arguments = mask_known_values(tc.arguments, refmap, new, "assistant:remask")
        return known | masked

    def _ensure_review(self, state: ChatState, ctx: TurnContext, started_in_review: bool) -> None:
        """Safety net: after a change that leaves the profile complete, the refreshed read-only summary is shown, so a
        correction made during review is always visible for explicit confirmation (the model may forget to call
        request_confirmation again)."""
        if not (ctx.profile_changed and state.phase == "collect" and pv.is_complete(state.profile)):
            return
        from shared.contracts.chat import ReviewSnapshot

        state.phase, state.review = "review", ReviewSnapshot(revision=state.profileRevision)
        ctx.events.append(PresentationEvent(type="show_review", revision=state.profileRevision))
        self.metrics.record(
            "tool",
            tool_name="review_refresh",
            tool_result="after_correction" if started_in_review else "after_completion",
            mode=self.mode,
        )

    @staticmethod
    def _clean_reply(text: str) -> str:
        """Drop internal validation jargon that must never reach the user (e.g. "(0 digits)", reason codes)."""
        text = re.sub(r"\s*\(\s*0\s*(?:digits?|ספרות)\s*\)", "", text)
        text = re.sub(
            r"\b(?:reference_digits|expected_digits|stale_invalid_reference|reference_required|"
            r"wrong_reference_kind|not_9_digits|checksum_failed|out_of_range)\b",
            "",
            text,
        )
        return re.sub(r"[ \t]{2,}", " ", text).strip()

    # ------------------------------------------------------------------ Q&A
    async def fetch_gateway_mode(self) -> str | None:
        """The Gateway's configured mode from its config-only /ready endpoint (never a billed provider call)."""
        try:
            mode = (await self.gateway.get_json("/ready")).get("mode")
        except Exception:  # unreachable / not ready yet: unknown, the post-embedding check still applies
            return None
        if mode in ("mock", "live"):
            self.gateway_mode = mode
            return mode
        return None

    def _mode_mismatch(self, gateway_mode: str | None) -> ServiceError | None:
        if self.index is None or gateway_mode is None or gateway_mode == self.index.mode:
            return None
        return ServiceError(
            ErrorCode.INDEX_MODE_MISMATCH,
            f"index built in {self.index.mode} mode but gateway is {gateway_mode}; "
            "set KNOWLEDGE_INDEX_DIR to the matching index and restart chat",
        )

    async def _qa_turn(self, state: ChatState, message: str, locale: str) -> tuple[str, list[SourceRef]]:
        if self.index is None:
            raise ServiceError(ErrorCode.INDEX_MISSING, "knowledge index not built")
        # Fail fast BEFORE the billed query embedding when the index cannot match the Gateway's embedding space.
        err = self._mode_mismatch(self.gateway_mode or await self.fetch_gateway_mode())
        if err:
            raise err
        hmo, tier = state.profile.hmo, state.profile.tier
        assert hmo and tier  # guaranteed by normalize_state (confirmed, complete profile)
        refmap = RefMap()
        vocab = get_vocabulary(15_000, frozenset(self.index.vocabulary | MEDICAL_TERMS_EN))
        known = self._known_values(state)
        question = sanitize_text(
            message, refmap, vocab, policy=QA_POLICY, known_values=known, provenance="user:cur"
        )
        qa_hist = [h for h in state.history if h.phase == "qa"][-4:]
        hist_msgs = [
            Message(
                role=h.role,
                content=sanitize_text(
                    h.content,
                    refmap,
                    vocab,
                    policy=QA_POLICY,
                    known_values=known,
                    provenance=f"{h.role}:h{i}",
                ),
            )
            for i, h in enumerate(qa_hist)
        ]

        # Context-aware retrieval queries (sanitized text only, references removed) - see rewrite_queries.
        prev_user = [m.content or "" for m in hist_msgs if m.role == "user"]
        queries = rewrite_queries(question, prev_user[-1] if prev_user else "", self.kb_terms)
        hits = await self._retrieve(queries, hmo, tier, refmap, state)
        allowed: dict[str, Hit] = {h.record["id"]: h for h in hits}

        complexity = "complex" if (len(message.split()) > 30 or message.count("?") > 1) else "routine"
        # The answer follows the language of the question (not the UI language, not the Hebrew sources); a message
        # without letters ("2?") falls back to the UI language.
        answer_lang = text_language(message) or locale
        context = {
            "locale": locale,
            "answer_language": LANGUAGE_NAMES[answer_lang],
            "hmo": hmo,
            "tier": tier,
            "sources": [self._source_payload(h) for h in hits],
        }
        messages = [
            Message(role="system", content=self.qa_prompt),
            Message(role="system", content="CONTEXT_JSON:" + json.dumps(context, ensure_ascii=False)),
            *hist_msgs,
            Message(role="user", content=question),
        ]
        escalated = False
        answer, cited, status, accepted = "", [], "answer", False
        for round_no in range(MAX_QA_ROUNDS + 1):
            route = RouteHint(complexity=complexity)  # type: ignore[arg-type]
            if escalated:
                route = RouteHint(escalate=True, escalation_reason="ungrounded_answer")
            req = GatewayChatRequest(
                purpose=Purpose.QA,
                messages=messages,
                tools=QA_TOOLS if round_no < MAX_QA_ROUNDS else None,
                tool_choice="auto" if round_no < MAX_QA_ROUNDS else None,
                response_format={"type": "json_object"},
                max_output_tokens=600,
                route=route,
                prompt_version=QA_PROMPT_VERSION,
            )
            resp = await self._call(req, refmap, state)
            if resp.tool_calls:
                messages.append(Message(role="assistant", content=resp.content, tool_calls=resp.tool_calls))
                for tc in resp.tool_calls[:2]:
                    result = await self._search_tool(
                        tc.name, tc.arguments, hmo, tier, refmap, vocab, allowed, state
                    )
                    messages.append(
                        Message(
                            role="tool", tool_call_id=tc.id, content=json.dumps(result, ensure_ascii=False)
                        )
                    )
                for tc in resp.tool_calls[2:]:
                    messages.append(
                        Message(
                            role="tool",
                            tool_call_id=tc.id,
                            content=json.dumps({"ok": False, "error": "too_many_calls"}),
                        )
                    )
                continue
            answer, cited, status = self._parse_answer(resp.content)
            problems = self._answer_problems(status, answer, cited, allowed, answer_lang)
            if not problems:
                accepted = True
                break
            self.metrics.record(
                "qa_grounding", reason=",".join(problems), mode=self.mode, escalated=escalated
            )
            if escalated:
                # a grounded answer in the wrong language is still better than the fallback list
                accepted = problems == ["language"]
                break
            escalated = True
            messages.append(Message(role="system", content=self._rejection_note(problems, answer_lang)))
        plan = PLAN_LABELS[answer_lang]
        no_info = TEXT[answer_lang]["no_info"].format(hmo=plan[hmo], tier=plan[tier])
        if not accepted:  # rejected twice, or the rounds ran out on a rejected answer: never show it
            answer, cited = self._fallback_answer(hits, answer_lang, no_info)
        elif status == "not_found":
            # worded by the application: a "not found" can then never carry an unsupported claim
            answer, cited = no_info, []
        elif status != "answer":
            cited = []  # clarifying questions / declined requests carry no benefit information
        answer = self._restore_reply(answer, refmap)
        refs = [
            SourceRef(
                id=i,
                file=allowed[i].record["file"],
                category=allowed[i].record["category"],
                service=allowed[i].record["service"],
                service_en=allowed[i].record.get("service_en") or "",
                hmo=allowed[i].record["hmo"],
                tier=allowed[i].record["tier"],
                score=allowed[i].score,
            )
            for i in cited
            if i in allowed
        ]
        return answer, refs

    async def _retrieve(
        self, queries: str | list[str], hmo: str, tier: str, refmap: RefMap, state: ChatState
    ) -> list[Hit]:
        """Retrieve for one or more queries in ONE embedding request; every search uses the same deterministic
        HMO/tier filter and threshold. Several queries are merged by ``merge_hits`` (the first query is primary)."""
        assert self.index is not None
        queries = [q for q in ([queries] if isinstance(queries, str) else queries) if q.strip()]
        if not queries:
            return []
        # KB-grounded expansion: named services get their canonical bilingual KB label (Hebrew service names alone
        # embed poorly with ADA-002); applies to model tool queries too
        queries = [self.index.expand_query(q) for q in queries]
        for q in queries:
            self._origin_guard(q, refmap, state)
        emb = await self.gateway.embed(EmbeddingRequest(purpose=EmbeddingPurpose.QUERY, inputs=queries))
        self.gateway_mode = emb.mode
        err = self._mode_mismatch(emb.mode)
        if err:
            raise err
        threshold = self.s.rag_threshold_live if emb.mode == "live" else self.s.rag_threshold_mock
        per_query = [
            self.index.search(vec, hmo=hmo, tier=tier, top_k=self.s.rag_top_k, threshold=threshold)
            for vec in emb.vectors
        ]
        hits = merge_hits(per_query, self.s.rag_top_k)
        if hits and self.s.rag_expand_category:
            # Complete the best hit's category for this plan (ranked by the primary query). Only when retrieval found
            # evidence above the threshold - an off-topic question still gets no sources.
            seen = {h.record["id"] for h in hits}
            siblings = self.index.category_siblings(
                emb.vectors[0], hmo=hmo, tier=tier, category=hits[0].record["category"]
            )
            hits += [h for h in siblings if h.record["id"] not in seen][:MAX_CATEGORY_SIBLINGS]
        self.metrics.record(
            "rag",
            rag_results=len(hits),
            rag_top_score=hits[0].score if hits else None,
            count=len(queries),
            mode=self.mode,
        )
        return hits

    async def _search_tool(
        self,
        name: str,
        raw: str,
        hmo: str,
        tier: str,
        refmap: RefMap,
        vocab,
        allowed: dict[str, Hit],
        state: ChatState,
    ) -> dict[str, Any]:
        if name != "search_medical_services":
            self.metrics.record("tool", tool_name=name[:40], tool_result="protocol_error", mode=self.mode)
            return {"ok": False, "error": "unknown_tool"}
        try:
            args = json.loads(raw or "{}")
            q = str(args.get("query", ""))[:200] if isinstance(args, dict) and set(args) <= {"query"} else ""
        except json.JSONDecodeError:
            q = ""
        if not q:
            self.metrics.record("tool", tool_name=name, tool_result="protocol_error", mode=self.mode)
            return {"ok": False, "error": "invalid_arguments"}
        q = TOKEN_RE.sub(" ", sanitize_text(q, refmap, vocab, policy=QA_POLICY, provenance="model:q"))
        hits = await self._retrieve(q, hmo, tier, refmap, state)
        for h in hits:
            allowed.setdefault(h.record["id"], h)
        self.metrics.record("tool", tool_name=name, tool_result="ok", mode=self.mode)
        return {"ok": True, "sources": [self._source_payload(h) for h in hits]}

    @staticmethod
    def _source_payload(h: Hit) -> dict[str, Any]:
        r = h.record
        return {
            "id": r["id"],
            "category": r["category"],
            "service": r["service"],
            **({"service_en": r["service_en"]} if r.get("service_en") else {}),
            "kind": r["kind"],
            "benefit": r["benefit"],
            "text": r["text"],
        }

    @staticmethod
    def _parse_answer(content: str | None) -> tuple[str, list[str], str]:
        """(answer, cited ids, status). A reply without a known status is treated as an "answer", the strictest
        kind: it must cite sources."""
        if not content:
            return "", [], "answer"
        try:
            data = json.loads(content)
            if isinstance(data, dict):
                ids = data.get("source_ids") or []
                status = data.get("status")
                return (
                    str(data.get("answer", "")),
                    [str(i) for i in ids if isinstance(i, str)][:12] if isinstance(ids, list) else [],
                    status if status in QA_STATUSES else "answer",
                )
        except json.JSONDecodeError:
            pass
        return content, [], "answer"

    @staticmethod
    def _answer_problems(
        status: str, answer: str, cited: list[str], allowed: dict[str, Hit], answer_lang: str
    ) -> list[str]:
        """Deterministic acceptance check of a model reply; an empty list means accepted.

        - "answer" (benefit information) must cite at least one retrieved source, only retrieved sources, and every
          number in it must appear in the cited sources. Without retrieved sources no "answer" can pass.
        - "not_found" is replaced by the application's own wording, so its text is not checked.
        - "clarify" / "other" carry no benefit information: they may not cite unknown sources or contain numbers.
        - every reply that is shown must be in the language of the question.
        """
        if not answer.strip():
            return ["empty"]
        if status == "not_found":
            return []
        problems = []
        if any(c not in allowed for c in cited):
            problems.append("unknown_source")
        elif status == "answer" and not cited:
            problems.append("no_source")
        # list ordinals ("1. ...", "2) ...") are layout, not facts - only numbers inside the text must be grounded
        body = LIST_ORDINAL_RE.sub("", TOKEN_RE.sub(" ", answer))
        numbers = {n.rstrip("%") for n in NUM_RE.findall(body)}
        if numbers and not problems:
            corpus = " ".join(allowed[c].record["text"] for c in cited)
            if not numbers <= {n.rstrip("%") for n in NUM_RE.findall(corpus)}:
                problems.append("number")
        if (text_language(answer) or answer_lang) != answer_lang:
            problems.append("language")
        return problems

    @staticmethod
    def _rejection_note(problems: list[str], answer_lang: str) -> str:
        parts = ["Your previous reply was rejected."]
        if set(problems) - {"language"}:
            parts.append(
                'A reply with status "answer" must cite at least one source id, only ids that were provided, and '
                "may contain only numbers that appear in the cited sources. If the sources do not contain what was "
                'asked, use status "not_found" - do not answer from general knowledge.'
            )
        if "language" in problems:
            parts.append(
                f"Write the answer in {LANGUAGE_NAMES[answer_lang]} (translate the source text; keep numbers exactly)."
            )
        return " ".join(parts)

    @staticmethod
    def _fallback_answer(hits: list[Hit], lang: str, no_info: str) -> tuple[str, list[str]]:
        benefit_hits = [h for h in hits if h.record["kind"] in ("benefit", "contact")][:3]
        if not benefit_hits:
            return no_info, []

        def name(r: dict[str, Any]) -> str:  # the knowledge base is Hebrew; English names exist for services
            return (r.get("service_en") if lang == "en" else "") or r["service"]

        lines = [f"• {name(h.record)}: {h.record['benefit']}" for h in benefit_hits]
        return TEXT[lang]["fallback_intro"] + "\n" + "\n".join(lines), [h.record["id"] for h in benefit_hits]

    # ------------------------------------------------------------------ egress
    def _origin_guard(self, req, refmap: RefMap, state: ChatState) -> None:
        p = state.profile
        sensitive = [v for v in (p.firstName, p.lastName, p.idNumber, p.cardNumber) if v]
        # Digit/e-mail refs are always sensitive; free-text word refs were masked by policy (some only because of
        # capitalization), so they are not re-checked here to avoid false blocks on public KB words.
        sensitive += [e.original for e in refmap.entries() if e.kind.value in ("D", "E")]
        try:
            if isinstance(req, str):
                guard.enforce(req, sensitive_values=sensitive)
            else:
                guard.enforce_request(req, sensitive_values=sensitive)
        except guard.PrivacyBlockedError as exc:
            self.metrics.record("privacy_block", privacy_categories=exc.categories, mode=self.mode)
            raise

    async def _call(self, req: GatewayChatRequest, refmap: RefMap, state: ChatState):
        self._origin_guard(req, refmap, state)
        resp = await self.gateway.chat(req)
        self.mode = self.gateway_mode = resp.mode
        return resp

    @staticmethod
    def _restore_reply(text: str, refmap: RefMap) -> str:
        """Restore this request's refs for display to the same user; drop unknown/forged tokens.

        A reference placed directly before a digit-count unit ("must be [[D1]] digits") is a count, not a value: an
        identifier is never printed there (the model copied the ID reference into the rule); its digit count is."""

        def sub(m: re.Match[str]) -> str:
            unit = m.group("unit") or ""
            try:
                entry = refmap.get(m.group(0)[: len(m.group(0)) - len(unit)])
            except UnknownRefError:
                return unit.lstrip()
            if unit and entry.kind.value == "D":
                digits = sum(c.isdigit() for c in entry.original)
                if digits > 2:  # a count has 1-2 digits; never print an identifier as a count
                    return f"{digits}{unit}"
            return entry.original + unit

        return RESTORE_RE.sub(sub, text).strip()
