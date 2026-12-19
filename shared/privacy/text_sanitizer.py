"""Local free-text sanitization: replace personal spans with request-local opaque refs BEFORE any LLM egress.

Layers (all local, no external detector, no LLM):
1. Neutralize user-typed ``[[...]]`` so only server-minted tokens exist.
2. Known values (already collected profile values) -> exact/normalized match.
3. E-mails.
4. Digit runs (phone/ID/card/date/age) -> ``D`` refs with digit-count hint (policy decides the minimum length).
5. Words not in the allowlist vocabulary, names on the denylist, capitalized mid-sentence Latin words and words that
   follow a name cue ("my name is", "שמי", "קוראים לי" ...) -> ``W`` refs.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from shared.privacy.refs import TOKEN_RE, RefKind, RefMap, neutralize_token_shapes
from shared.privacy.vocabulary import FUNCTION_WORDS_EN, FUNCTION_WORDS_HE, Vocabulary

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# digit groups joined by single separators: 050-123 4567, 03.555.1234, 123456789
DIGIT_RUN_RE = re.compile(r"(?<!\d)\+?\d(?:\d|[\-\s./](?=\d)){0,24}(?!\d)")
WORD_RE = re.compile(r"[A-Za-z֐-׿][A-Za-z֐-׿'׳״\"\-]*")
HEBREW_PREFIX_HYPHEN_RE = re.compile(r"[והבלמשכ]{1,2}[\-־]")

NAME_CUES = [
    ("my", "name", "is"),
    ("name", "is"),
    ("name's",),
    ("named",),
    ("call", "me"),
    ("i", "am", "called"),
    ("first", "name"),
    ("last", "name"),
    ("surname",),
    ("family", "name"),
    ("שמי",),
    ("השם", "שלי"),
    ("קוראים", "לי"),
    ("שם", "פרטי"),
    ("שם", "משפחה"),
    ("שם", "המשפחה"),
    ("שם", "פרטי:"),
    ("השם", "הפרטי"),
    ("ושם", "המשפחה"),
    ("ושם", "משפחה"),
]
CUE_STOP = (
    FUNCTION_WORDS_EN
    | FUNCTION_WORDS_HE
    | {
        "and",
        "ו",
        "גיל",
        "age",
        "id",
        "from",
        "בן",
        "בת",
        "ואני",
        "גר",
        "גרה",
        "years",
        "old",
        "male",
        "female",
        "זכר",
        "נקבה",
        "אישה",
        "גבר",
        # another field label or a question ("what is your first name and last name?") is not a name
        "first",
        "last",
        "name",
        "surname",
        "family",
        "your",
        "what",
        "שם",
        "ושם",
        "משפחה",
        "המשפחה",
        "פרטי",
        "הפרטי",
        "שלך",
        "מה",
    }
)
# filler between a name cue and the name: skipped without masking and without ending the cue
# ("my last name is actually X", "השם הפרטי שלי הוא X")
CUE_SKIP = {"is", "actually", "really", "just", "my", "שלי", "הוא", "היא", "בעצם", "זה"}


@dataclass(frozen=True)
class SanitizePolicy:
    min_digit_run: int = 1  # collect phase: mask every number (ages, IDs, cards ...)
    mask_unknown_words: bool = True
    name_cues: bool = True
    capitalized_latin: bool = True


COLLECT_POLICY = SanitizePolicy(min_digit_run=1)
QA_POLICY = SanitizePolicy(min_digit_run=5)


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def _mask_known_values(text: str, refmap: RefMap, known_values: list[str], provenance: str) -> str:
    for value in sorted({v for v in known_values if v and len(v.strip()) >= 2}, key=len, reverse=True):
        v = value.strip()
        if _digits(v) == v:  # numeric identifiers: match ignoring separators
            pattern = r"(?<!\d)" + r"[\s\-./]?".join(re.escape(c) for c in v) + r"(?!\d)"
        else:
            parts = [re.escape(p) for p in v.split()]
            pattern = r"(?<![\w])(?:[והבלמשכ]{0,2})?" + r"\s+".join(parts) + r"(?![\w])"
        kind = RefKind.DIGITS if _digits(v) == v else RefKind.WORD
        text = re.sub(
            pattern, lambda m, k=kind: refmap.add(m.group(0), k, provenance), text, flags=re.IGNORECASE
        )
    return text


def mask_known_values(text: str, refmap: RefMap, known_values: list[str], provenance: str) -> str:
    """Mask newly known profile values in already-sanitized text (existing refs are left untouched)."""
    return _mask_known_values(text, refmap, known_values, provenance)


def sanitize_text(
    text: str,
    refmap: RefMap,
    vocabulary: Vocabulary,
    *,
    policy: SanitizePolicy = COLLECT_POLICY,
    known_values: list[str] | None = None,
    provenance: str = "text",
) -> str:
    text = neutralize_token_shapes(_norm(text))
    if known_values:
        text = _mask_known_values(text, refmap, known_values, provenance)

    text = EMAIL_RE.sub(lambda m: refmap.add(m.group(0), RefKind.EMAIL, provenance), text)

    def _one(core: str) -> str:
        return (
            core
            if len(_digits(core)) < policy.min_digit_run
            else refmap.add(core, RefKind.DIGITS, provenance)
        )

    def _digit_sub(m: re.Match[str]) -> str:
        raw = m.group(0)
        if len(_digits(raw)) < policy.min_digit_run:
            return raw
        # keep trailing sentence punctuation outside the ref
        core = raw.rstrip(".-/ ")
        tail = raw[len(core) :]
        parts = re.split(r"(\s+)", core)
        if len(parts) > 1 and any(len(_digits(g)) >= 7 for g in parts[0::2]):
            # space-separated values ("000000018 012345678", "41 000000018") are separate answers, not one
            # grouped number; short groups ("050 123 4567", "000 000 018") stay one value.
            return "".join(g if i % 2 else _one(g) for i, g in enumerate(parts)) + tail
        return refmap.add(core, RefKind.DIGITS, provenance) + tail

    # Do not touch digits that are part of already-minted tokens.
    pieces = TOKEN_RE.split(text)
    # TOKEN_RE has 3 groups -> split yields [text, g1, g2, g3, text, ...]; rebuild carefully.
    rebuilt: list[str] = []
    tokens = TOKEN_RE.findall(text)
    plain_parts = pieces[0::4]
    for i, part in enumerate(plain_parts):
        rebuilt.append(DIGIT_RUN_RE.sub(_digit_sub, part))
        if i < len(tokens):
            k, n, nonce = tokens[i]
            rebuilt.append(f"[[{k}{n}_{nonce}]]")
    text = "".join(rebuilt)

    if policy.mask_unknown_words:
        text = _mask_words(text, refmap, vocabulary, policy, provenance)
    return text


def _mask_words(
    text: str, refmap: RefMap, vocabulary: Vocabulary, policy: SanitizePolicy, provenance: str
) -> str:
    out: list[str] = []
    pos = 0
    recent: list[str] = []  # lower-cased recent plain words (for cue detection)
    cue_budget = 0
    sentence_start = True
    token_spans = [(m.start(), m.end()) for m in TOKEN_RE.finditer(text)]

    def in_token(i: int) -> bool:
        return any(s <= i < e for s, e in token_spans)

    for m in WORD_RE.finditer(text):
        if in_token(m.start()):
            continue
        word = m.group(0)
        between = text[pos : m.start()]
        out.append(between)
        if re.search(r"[.!?\n:]", between):
            sentence_start = True
            cue_budget = 0
        if re.search(r"[,;()]", between):
            cue_budget = 0
        # already-masked tokens between words consume the cue (e.g. a known first name)
        cue_budget = max(0, cue_budget - len(TOKEN_RE.findall(between)))
        lw = word.lower()
        if HEBREW_PREFIX_HYPHEN_RE.fullmatch(word):  # "ל-41", "ב-2020": a grammatical prefix, not a value
            out.append(word)
            pos = m.end()
            sentence_start = False
            continue

        mask = False
        if cue_budget > 0 and lw in CUE_SKIP:
            out.append(word)
            pos = m.end()
            sentence_start = False
            recent = ([*recent, lw])[-3:]
            continue
        if cue_budget > 0:
            if lw in CUE_STOP or lw.strip(",") in CUE_STOP:
                cue_budget = 0
            else:
                mask = True
                cue_budget -= 1
        if not mask and not vocabulary.is_allowed(word):
            mask = True
        if (
            not mask
            and policy.capitalized_latin
            and word[0].isascii()
            and word[0].isupper()
            and not sentence_start
            and lw not in {"i", "i'm", "id", "hmo"}
            and lw not in _DOMAIN_CAPS
        ):
            mask = True

        out.append(refmap.add(word, RefKind.WORD, provenance) if mask else word)
        pos = m.end()
        sentence_start = False
        recent = ([*recent, lw])[-3:]
        if policy.name_cues and not mask:
            for cue in NAME_CUES:
                if tuple(recent[-len(cue) :]) == cue:
                    cue_budget = 3
                    break
    out.append(text[pos:])
    return "".join(out)


_DOMAIN_CAPS = {"maccabi", "meuhedet", "clalit", "leumit", "gold", "silver", "bronze", "hmo", "id"}
