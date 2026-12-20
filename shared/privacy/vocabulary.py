"""Allowlist vocabularies used to decide which words may be shown to an LLM verbatim.

Policy: a word is kept only if it is a frequent word in English/Hebrew (wordfreq), or a domain term, and is not a
known personal name. Everything else is masked. This is deliberately conservative (it over-masks rare words).
"""

from __future__ import annotations

from functools import lru_cache

from shared.privacy.names import NAME_DENYLIST

HEBREW_PREFIXES = "והבלמשכ"

# Domain terms the model needs to understand profile answers and questions (always allowed).
DOMAIN_TERMS = frozenset(
    """
    maccabi meuhedet clalit leumit hmo kupat holim gold silver bronze tier plan membership male female man woman
    other gender age id card number name first last surname family insurance yes no correct approve confirm
    מכבי מאוחדת כללית לאומית קופה קופת חולים זהב כסף ארד מסלול ביטוח חבר חברה זכר נקבה גבר אישה אשה בן בת מין
    גיל שנה שנים שנתיים תעודת זהות ת.ז ת"ז תז כרטיס מספר שם פרטי משפחה כן לא נכון מאשר מאשרת אישור תיקון לתקן
    """.split()
)

# Greetings / small talk the model must understand to reply like a person ("שלום, מה שלומך?" reached the model as
# "שלום מה [[W1]]" because "שלומך" is not a frequent word form). Names are still removed via NAME_DENYLIST.
CONVERSATION_TERMS = frozenset(
    """
    שלומך שלומכם שלומכן שלומו שלומה נשמע העניינים עניינים המצב מצב קורה בוקר צהריים ערב לילה טוב טובים טובה
    סבבה אחלה מעולה בסדר יופי רבה נעים מאוד להכיר תודה תודות ומה ואתה ואת
    whats what's how's hows sup howdy morning afternoon evening good fine great well nice meet thanks doing today
    """.split()
) | frozenset(
    # "the two numbers are the wrong way round" must reach the model readable (inflected forms are not frequent words)
    """
    swap swapped swapping switched reversed reverse opposite backwards round mixed
    הפוך הפוכים הפוכה ההפך להפך תחליף תחליפי להחליף החלפת התבלבלת התבלבלתי ביניהם
    """.split()
)

FUNCTION_WORDS_EN = frozenset(
    "a an the and or but i i'm im am is are was my me you your it its of to in on at for from with by as "
    "this that these those be been not no yes do does did please thanks thank hi hello hey".split()
)
FUNCTION_WORDS_HE = frozenset(
    "אני את אתה אתם הוא היא הם הן של על עם אל זה זו זאת כן לא גם רק או אבל כי אם יש אין שלי לי שלום היי תודה בבקשה".split()
)


@lru_cache(maxsize=4)
def frequent_words(lang: str, n: int) -> frozenset[str]:
    from wordfreq import top_n_list  # local import: heavy data load, done once

    return frozenset(top_n_list(lang, n))


MEDICAL_TERMS_EN = frozenset(
    """
    dental dentist teeth tooth cleaning checkup filling fillings root canal crown crowns implant implants
    orthodontics orthodontic braces whitening cosmetic optometry eye eyes vision glasses lenses contact laser
    pregnancy pregnant prenatal ultrasound birth fertility ivf genetic screening doula alternative acupuncture
    chiropractic reflexology naturopathy homeopathy shiatsu massage communication speech therapy stuttering
    language hearing voice workshop workshops smoking cessation nutrition diet stress parenting fitness discount
    coverage covered benefit benefits cost price free percent treatment treatments appointment
    """.split()
)


def stem_he(word: str) -> str:
    """Very light Hebrew stem: strip up to two prefix letters, keep the first 4 letters."""
    w = word
    for _ in range(2):
        if len(w) > 3 and w[0] in HEBREW_PREFIXES:
            w = w[1:]
    return w[:4]


class Vocabulary:
    def __init__(self, *, top_n: int = 8_000, extra_terms: frozenset[str] = frozenset()):
        base = frequent_words("en", top_n) | frequent_words("he", top_n)
        self._allowed = (
            base | DOMAIN_TERMS | CONVERSATION_TERMS | FUNCTION_WORDS_EN | FUNCTION_WORDS_HE | extra_terms
        ) - NAME_DENYLIST
        # Stems of domain/KB terms (e.g. "סתימות" -> "סתימ" also admits "סתימה"); only for words of 4+ letters.
        self._stems = frozenset(stem_he(t) for t in extra_terms if len(t) >= 4 and "א" <= t[0] <= "ת")

    def is_allowed(self, word: str) -> bool:
        w = word.lower().strip("'\"׳״")
        if len(w) <= 1:
            return True
        if w in NAME_DENYLIST:
            return False
        if w in self._allowed:
            return True
        # Hebrew one/two-letter prefixes (ו, ה, ב, ל, מ, ש, כ): "ובמכבי" -> "מכבי"
        stripped = w
        for _ in range(2):
            if len(stripped) > 2 and stripped[0] in HEBREW_PREFIXES:
                stripped = stripped[1:]
                if stripped in NAME_DENYLIST:
                    return False
                if stripped in self._allowed:
                    return True
        if self._stems and len(w) >= 4 and stem_he(w) in self._stems:
            return True
        return False


@lru_cache(maxsize=8)
def get_vocabulary(top_n: int = 8_000, extra_terms: frozenset[str] = frozenset()) -> Vocabulary:
    return Vocabulary(top_n=top_n, extra_terms=extra_terms)
