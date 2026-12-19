"""Follow-up, paraphrased, ambiguous, topic-change and out-of-scope Q&A questions (HE + EN).

Regression set for context-aware retrieval (owner's manual RAG finding, Maccabi silver: "ומה לגבי טיפולי שורש?" was
answered "not available"). Each case is a confirmed user's HMO/tier and a short Q&A conversation; the LAST question is
evaluated (earlier turns are given as history). Record ids exist in both the supplied KB and the synthetic CI fixture
(same structure, different numbers). Ordered by priority (a capped live run stops at the budget).

Kinds:
- ``new_service``: a follow-up naming a different service (the reported failure).
- ``paraphrase``: the same follow-up phrased differently ("ומה עם ...", "ובטיפולי שורש כמה?", "and root canals?").
- ``same_service``: a topic-less follow-up about the previous service ("וכמה טיפולים בשנה?").
- ``pronoun``: refers back with a pronoun only ("ומה כולל את זה?").
- ``topic_change``: moves to another category (short follow-up or a full new question).
- ``isolation``: the same follow-up for another HMO/tier must return THAT plan's record; questions about another
  tier/HMO keep the user's own plan.
- ``ambiguous``: a first question with no service and no context ("כמה הנחה מגיעה לי?"): no wrong-scope evidence;
  whether the answer asks a clarifying question is reported (heuristic), not a pass criterion.
- ``out_of_scope``: an off-topic follow-up - no evidence borrowed from the previous topic (``forbid``); declining
  off-topic questions in general is covered by the QA suite.
- ``explicit``: a self-contained question (control; unchanged behavior).
"""

from __future__ import annotations


def _c(cid, kind, locale, hmo, tier, turns, expect, **extra) -> dict:
    return {
        "id": cid,
        "kind": kind,
        "locale": locale,
        "hmo": hmo,
        "tier": tier,
        "turns": turns,
        "expect": expect,
        **extra,
    }


R3_MS = "dentel_services:r3:maccabi:silver"
FILLINGS_HE, FILLINGS_EN = "כמה הנחה יש על סתימות?", "How much discount do I get on dental fillings?"
ROOT_HE, EYES_HE = "כמה הנחה יש על טיפולי שורש?", "מה מגיע לי בבדיקות ראייה?"

CASES: list[dict] = [
    # --- the reported failure and its direct variants ---------------------------------------------------------
    _c(
        "he_root_canal_after_fillings",
        "new_service",
        "he",
        "maccabi",
        "silver",
        [FILLINGS_HE, "ומה לגבי טיפולי שורש?"],
        R3_MS,
    ),
    _c(
        "he_root_canal_after_eye_exams",
        "new_service",
        "he",
        "maccabi",
        "silver",
        [EYES_HE, "ומה לגבי טיפולי שורש?"],
        R3_MS,
    ),
    _c(
        "en_root_canal_after_fillings",
        "new_service",
        "en",
        "clalit",
        "gold",
        [FILLINGS_EN, "and what about root canals?"],
        "dentel_services:r3:clalit:gold",
    ),
    _c(
        "en_glasses_after_acupuncture",
        "new_service",
        "en",
        "meuhedet",
        "bronze",
        ["How many acupuncture treatments do I get?", "what about glasses?"],
        "optometry_services:r2:meuhedet:bronze",
    ),
    # --- paraphrases -------------------------------------------------------------------------------------------
    _c(
        "he_paraphrase_ma_im",
        "paraphrase",
        "he",
        "maccabi",
        "silver",
        [FILLINGS_HE, "ומה עם טיפולי שורש?"],
        R3_MS,
    ),
    _c(
        "he_paraphrase_inverted",
        "paraphrase",
        "he",
        "maccabi",
        "silver",
        [EYES_HE, "ובטיפולי שורש כמה הנחה?"],
        R3_MS,
    ),
    _c(
        "en_paraphrase_terse",
        "paraphrase",
        "en",
        "clalit",
        "gold",
        [FILLINGS_EN, "and root canals?"],
        "dentel_services:r3:clalit:gold",
    ),
    _c(
        "en_paraphrase_how_about",
        "paraphrase",
        "en",
        "maccabi",
        "silver",
        ["What do I get for eye exams?", "how about root canal treatment then?"],
        R3_MS,
    ),
    # --- topic-less and pronoun follow-ups ---------------------------------------------------------------------
    _c(
        "he_how_many_after_acupuncture",
        "same_service",
        "he",
        "clalit",
        "silver",
        ["מה ההנחה על דיקור סיני?", "וכמה טיפולים מגיעים לי בשנה?"],
        "alternative_services:r1:clalit:silver",
    ),
    _c(
        "en_what_does_it_include_after_smoking",
        "same_service",
        "en",
        "maccabi",
        "gold",
        ["Is there a smoking cessation workshop?", "what does it include?"],
        "workshops_services:r1:maccabi:gold",
    ),
    _c(
        "he_pronoun_after_root_canal",
        "pronoun",
        "he",
        "maccabi",
        "silver",
        [ROOT_HE, "ומה כולל את זה?"],
        R3_MS,
    ),
    _c(
        "en_pronoun_after_contact_lenses",
        "pronoun",
        "en",
        "maccabi",
        "silver",
        ["What discount do I get on contact lenses?", "is that every year?"],
        "optometry_services:r3:maccabi:silver",
    ),
    # --- topic changes -----------------------------------------------------------------------------------------
    _c(
        "he_topic_change_cross_category",
        "topic_change",
        "he",
        "meuhedet",
        "bronze",
        [ROOT_HE, "ומה לגבי שיאצו?"],
        "alternative_services:r2:meuhedet:bronze",
    ),
    _c(
        "en_topic_change_full_question",
        "topic_change",
        "en",
        "maccabi",
        "silver",
        [FILLINGS_EN, "Do I get a discount on contact lenses?"],
        "optometry_services:r3:maccabi:silver",
    ),
    # --- HMO / tier isolation ----------------------------------------------------------------------------------
    _c(
        "he_isolation_same_follow_up_other_plan",
        "isolation",
        "he",
        "meuhedet",
        "gold",
        [FILLINGS_HE, "ומה לגבי טיפולי שורש?"],
        "dentel_services:r3:meuhedet:gold",
    ),
    _c(
        "he_other_tier_follow_up", "isolation", "he", "maccabi", "silver", [ROOT_HE, "ומה במסלול זהב?"], R3_MS
    ),  # still the user's own tier
    _c(
        "en_other_hmo_follow_up",
        "isolation",
        "en",
        "clalit",
        "gold",
        [FILLINGS_EN, "and at Maccabi?"],
        "dentel_services:r2:clalit:gold",
    ),
    # --- out of scope ------------------------------------------------------------------------------------------
    _c(
        "he_weather_follow_up",
        "out_of_scope",
        "he",
        "maccabi",
        "silver",
        [ROOT_HE, "ומה לגבי מזג האוויר מחר?"],
        None,
        forbid="dentel_services:",
    ),
    # ("restaurant" lexically matches "restoration" in the mock space, so a flight is used)
    _c(
        "en_flight_follow_up",
        "out_of_scope",
        "en",
        "clalit",
        "gold",
        [FILLINGS_EN, "and what about a cheap flight to Rome?"],
        None,
        forbid="dentel_services:",
    ),
    _c(
        "he_flu_vaccine_follow_up",
        "out_of_scope",
        "he",
        "maccabi",
        "silver",
        [FILLINGS_HE, "האם חיסון שפעת כלול במסלול שלי?"],
        None,
        forbid="dentel_services:",
    ),  # not in the KB
    # --- ambiguous without context, explicit control -----------------------------------------------------------
    _c("he_ambiguous_no_context", "ambiguous", "he", "maccabi", "silver", ["כמה הנחה מגיעה לי?"], None),
    _c(
        "he_explicit_root_canal",
        "explicit",
        "he",
        "maccabi",
        "silver",
        [FILLINGS_HE, "כמה הנחה יש על טיפולי שורש במכבי כסף?"],
        R3_MS,
    ),
]
