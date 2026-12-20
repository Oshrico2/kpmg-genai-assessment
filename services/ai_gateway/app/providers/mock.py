"""Deterministic offline provider. Clearly labeled ``mode=mock``; NOT evidence of model quality.

It imitates the *protocol* of the real model (native tool calls, JSON outputs, citations) so the complete workflows,
privacy guards and UI can be exercised without credentials or cost. It only ever sees sanitized payloads.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from collections.abc import Callable
from typing import Any

from services.ai_gateway.app.providers.base import ChatResult, EmbedResult
from shared.contracts.gateway import GatewayChatRequest, Message, Purpose, ToolCall
from shared.forms import form283

MOCK_DIM = 1536
REF_RE = re.compile(r"\[\[([WDET])(\d{1,4})_([a-z0-9]{4})\]\]")

FIELD_LABELS = {
    "en": {
        "firstName": "first name",
        "lastName": "last name",
        "idNumber": "ID number",
        "gender": "gender",
        "age": "age",
        "hmo": "HMO (Maccabi / Meuhedet / Clalit)",
        "cardNumber": "HMO card number",
        "tier": "membership tier (Gold / Silver / Bronze)",
    },
    "he": {
        "firstName": "שם פרטי",
        "lastName": "שם משפחה",
        "idNumber": "מספר תעודת זהות",
        "gender": "מין",
        "age": "גיל",
        "hmo": "קופת חולים (מכבי / מאוחדת / כללית)",
        "cardNumber": "מספר כרטיס קופה",
        "tier": "מסלול ביטוח (זהב / כסף / ארד)",
    },
}
HMO_WORDS = {
    "maccabi": "maccabi",
    "מכבי": "maccabi",
    "meuhedet": "meuhedet",
    "מאוחדת": "meuhedet",
    "clalit": "clalit",
    "כללית": "clalit",
}
TIER_WORDS = {
    "gold": "gold",
    "זהב": "gold",
    "silver": "silver",
    "כסף": "silver",
    "bronze": "bronze",
    "ארד": "bronze",
}
GENDER_WORDS = {
    "male": "male",
    "man": "male",
    "זכר": "male",
    "גבר": "male",
    "female": "female",
    "woman": "female",
    "נקבה": "female",
    "אישה": "female",
    "אשה": "female",
}
AFFIRM = {
    "yes",
    "correct",
    "confirm",
    "confirmed",
    "approve",
    "כן",
    "נכון",
    "מאשר",
    "מאשרת",
    "מאושר",
    "אישור",
}


SMALL_TALK_RE = re.compile(r"מה\s+שלומ|מה\s+נשמע|how\s+are\s+you|how\s*'?s\s+it\s+going", re.IGNORECASE)


SWAP_RE = re.compile(
    r"other way (?:a)?round|swap(?:ped)? them|swap the (?:two )?numbers|reversed|mixed (?:them )?up"
    r"|הפוך|להפך|תחליף ביניהם|החלפת ביניהם|להחליף ביניהם",
    re.IGNORECASE,
)


def _context(messages: list[Message]) -> dict[str, Any]:
    for m in messages:
        if m.role == "system" and m.content and m.content.startswith("CONTEXT_JSON:"):
            try:
                return json.loads(m.content[len("CONTEXT_JSON:") :])
            except json.JSONDecodeError:
                return {}
    return {}


def _strip_prefix(word: str) -> str:
    w = word.lower()
    for _ in range(2):
        if len(w) > 3 and w[0] in "והבלמשכ" and w[1:] in {**HMO_WORDS, **TIER_WORDS, **GENDER_WORDS}:
            return w[1:]
    return w


def _call(name: str, args: dict[str, Any]) -> ToolCall:
    return ToolCall(
        id=f"call_{uuid.uuid4().hex[:12]}", name=name, arguments=json.dumps(args, ensure_ascii=False)
    )


class MockProvider:
    name = "mock"

    def __init__(self, tap: Callable[[str, dict[str, Any]], None] | None = None):
        self.tap = tap

    async def chat(self, model_alias: str, request: GatewayChatRequest) -> ChatResult:
        if self.tap:
            self.tap(
                "chat",
                {
                    "model": f"mock-{model_alias}",
                    "messages": [m.model_dump() for m in request.messages],
                    "tools": [t.model_dump() for t in request.tools or []],
                },
            )
        if request.purpose is Purpose.COLLECT_USER:
            result = self._collect(request)
        elif request.purpose is Purpose.QA:
            result = self._qa(request)
        elif request.purpose is Purpose.EXTRACT:
            result = ChatResult(
                content=json.dumps(form283.mock_map_document(request.messages), ensure_ascii=False),
                finish_reason="stop",
            )
        else:
            result = ChatResult(content="ok", finish_reason="stop")
        # Rough, clearly-mock token counts (chars/4) so dashboards have shape; cost_status stays "mock".
        chars = sum(len(m.content or "") for m in request.messages)
        result.input_tokens = max(1, chars // 4)
        result.output_tokens = max(1, len(result.content or "") // 4 + 12 * len(result.tool_calls))
        return result

    # ------------------------------------------------------------------ collection
    def _collect(self, request: GatewayChatRequest) -> ChatResult:
        ctx = _context(request.messages)
        locale = ctx.get("locale", "en")
        last = request.messages[-1]
        if last.role == "tool":
            return self._after_tools(request.messages, ctx, locale)
        text = last.content or ""
        words = {_strip_prefix(w.strip(".,!?:;\"'")) for w in text.split()}

        if ctx.get("phase") == "review" and words & AFFIRM and not REF_RE.search(text):
            return ChatResult(
                content=None, tool_calls=[_call("confirm_user_profile", {})], finish_reason="tool_calls"
            )

        own = text.split("\n(references:", 1)[0]
        if SWAP_RE.search(own) and not REF_RE.search(own):  # "it's the other way round" - no numbers retyped
            return ChatResult(
                content=None, tool_calls=[_call("swap_id_and_card_numbers", {})], finish_reason="tool_calls"
            )

        fields = self._parse_fields(text, ctx)
        if fields:
            return ChatResult(
                content=None,
                tool_calls=[_call("update_user_profile", {"fields": fields})],
                finish_reason="tool_calls",
            )
        missing = [f for f, st in ctx.get("field_status", {}).items() if st != "valid"]
        ask = self._ask(missing, [], locale)
        if SMALL_TALK_RE.search(
            text.split("\n(references:", 1)[0]
        ):  # answer small talk first (prompt v4 rule)
            ask = (
                "שלום! אני בסדר, תודה ששאלת. "
                if locale == "he"
                else "Hi! I'm doing well, thanks for asking. "
            ) + ask
        return ChatResult(content=ask, finish_reason="stop")

    def _parse_fields(self, text: str, ctx: dict[str, Any]) -> dict[str, str]:
        """Imitates a careful model: labelled values by their cue, unlabelled ones by the order of the question it
        asked (CONTEXT_JSON.awaiting_answer_for), then by which field is still missing."""
        code_note = text.split("\n(references:", 1)[1] if "\n(references:" in text else ""
        # mapping decided in code by the ID check digit ("[[D1_x]] is the idNumber, [[D2_x]] is the cardNumber")
        by_check_digit = dict(
            re.findall(r"(\[\[D\d+_[a-z0-9]{4}\]\]) is the (idNumber|cardNumber)", code_note)
        )
        text = text.split("\n(references:", 1)[0]  # the value-free legend line is not user content
        legend = {h["ref"]: h for h in ctx.get("ref_legend", [])}
        status = ctx.get("field_status", {})
        pending = [f for f in ctx.get("awaiting_answer_for", []) if isinstance(f, str)]
        fields: dict[str, str] = {}
        lowered = text.lower()
        for raw in text.split():
            w = _strip_prefix(raw.strip(".,!?:;\"'()"))
            if w in HMO_WORDS:
                fields["hmo"] = HMO_WORDS[w]
            elif w in TIER_WORDS:
                fields["tier"] = TIER_WORDS[w]
            elif w in GENDER_WORDS:
                fields["gender"] = GENDER_WORDS[w]

        word_refs: list[str] = []
        bare_numbers: list[str] = []
        for m in REF_RE.finditer(text):
            tok = m.group(0)
            hint = legend.get(tok, {})
            before = lowered[: m.start()][-25:]
            if hint.get("kind") == "digits":
                n = int(hint.get("digits", 0))
                if any(k in before for k in ("card", "כרטיס")):
                    fields["cardNumber"] = tok
                elif re.search(r"\bid\b|ת\.ז|תז|זהות|ת\"ז|identity", before):
                    fields["idNumber"] = tok
                elif n <= 3:
                    fields["age"] = tok
                else:
                    bare_numbers.append(tok)
            elif hint.get("kind") == "word":
                word_refs.append(tok)
        targets = [f for f in pending if f in ("idNumber", "cardNumber") and f not in fields]
        targets += [
            f
            for f in ("idNumber", "cardNumber")
            if status.get(f) != "valid" and f not in fields and f not in targets
        ]
        if by_check_digit and set(by_check_digit) == set(bare_numbers):
            fields.update({f: tok for tok, f in by_check_digit.items()})
            bare_numbers = []
        for f, tok in zip(targets, bare_numbers, strict=False):
            fields[f] = tok
        if word_refs:
            before_first = lowered[: lowered.find(word_refs[0].lower())][-20:]
            name_pending = [f for f in pending if f in ("firstName", "lastName")]
            if any(k in before_first for k in ("last name", "surname", "משפחה")):
                fields["lastName"] = " ".join(word_refs)
            elif any(k in before_first for k in ("first name", "פרטי")):
                fields["firstName"] = word_refs[0]
            elif len(word_refs) >= 2:
                fields["firstName"] = word_refs[0]
                fields["lastName"] = " ".join(word_refs[1:])
            elif name_pending == ["lastName"] or status.get("firstName") == "valid":
                fields["lastName"] = word_refs[0]
            else:
                fields["firstName"] = word_refs[0]
        return fields

    def _after_tools(self, messages: list[Message], ctx: dict[str, Any], locale: str) -> ChatResult:
        results: list[tuple[str, dict[str, Any]]] = []
        names_by_id: dict[str, str] = {}
        for m in messages:
            for tc in m.tool_calls or []:
                names_by_id[tc.id] = tc.name
        for m in reversed(messages):
            if m.role != "tool":
                break
            try:
                results.append((names_by_id.get(m.tool_call_id or "", ""), json.loads(m.content or "{}")))
            except json.JSONDecodeError:
                continue
        for name, res in results:
            if name == "confirm_user_profile":
                if res.get("ok"):
                    return ChatResult(content=_t(locale, "confirmed"), finish_reason="stop")
                return ChatResult(content=_t(locale, "confirm_denied"), finish_reason="stop")
            if name == "request_confirmation":
                if res.get("ok"):
                    return ChatResult(content=_t(locale, "review"), finish_reason="stop")
                return ChatResult(
                    content=self._ask(res.get("missing", []), res.get("invalid", []), locale),
                    finish_reason="stop",
                )
        for name, res in results:
            if name == "swap_id_and_card_numbers" and not res.get("ok"):
                return ChatResult(content=_t(locale, "swap_failed"), finish_reason="stop")
            if name in ("update_user_profile", "validate_user_profile", "swap_id_and_card_numbers"):
                missing, invalid = res.get("missing", []), res.get("invalid", [])
                if res.get("order_assumed") and (missing or invalid):
                    return ChatResult(
                        content=_t(locale, "order_assumed") + " " + self._ask(missing, invalid, locale),
                        finish_reason="stop",
                    )
                if not missing and not invalid:
                    return ChatResult(
                        content=None,
                        tool_calls=[_call("request_confirmation", {})],
                        finish_reason="tool_calls",
                    )
                return ChatResult(content=self._ask(missing, invalid, locale), finish_reason="stop")
        return ChatResult(content=_t(locale, "generic"), finish_reason="stop")

    def _ask(self, missing: list[str], invalid: list[Any], locale: str) -> str:
        labels = FIELD_LABELS.get(locale, FIELD_LABELS["en"])
        parts = []
        inv_names = [i["field"] if isinstance(i, dict) else str(i) for i in invalid]
        if inv_names:
            parts.append(_t(locale, "invalid") + ", ".join(labels.get(f, f) for f in inv_names) + ".")
        if missing:
            parts.append(_t(locale, "missing") + ", ".join(labels.get(f, f) for f in missing[:3]) + "?")
        return " ".join(parts) or _t(locale, "generic")

    # ------------------------------------------------------------------ Q&A
    def _qa(self, request: GatewayChatRequest) -> ChatResult:
        ctx = _context(request.messages)
        locale = "he" if ctx.get("answer_language") == "Hebrew" else "en"
        sources = ctx.get("sources", [])
        if not sources:
            reply = {"status": "not_found", "answer": _t(locale, "no_info"), "source_ids": []}
            return ChatResult(content=json.dumps(reply, ensure_ascii=False), finish_reason="stop")
        top = sources[:1]
        if (
            locale == "en"
        ):  # the knowledge base is Hebrew: an English answer keeps the English name and the figures
            lines = [
                f"{s.get('service_en') or 'this service'}: "
                + (
                    " / ".join(re.findall(r"\d+(?:[.,]\d+)?%?", s.get("benefit", "")))
                    or "see the cited source"
                )
                for s in top
            ]
        else:
            lines = [f"{s.get('service', '')}: {s.get('benefit', s.get('text', ''))}" for s in top]
        answer = _t(locale, "qa_prefix") + " " + " | ".join(lines)
        reply = {"status": "answer", "answer": answer, "source_ids": [s["id"] for s in top]}
        return ChatResult(content=json.dumps(reply, ensure_ascii=False), finish_reason="stop")

    # ------------------------------------------------------------------ embeddings
    async def embed(self, inputs: list[str]) -> EmbedResult:
        if self.tap:
            self.tap("embeddings", {"model": "mock-embeddings", "input": inputs})
        return EmbedResult(
            vectors=[mock_embedding(t) for t in inputs], input_tokens=sum(len(t) // 4 for t in inputs)
        )

    async def aclose(self) -> None:
        return None


_STOP = frozenset(
    """את של על עם אל זה זו כל גם יש אין או אם כי מה כמה איזה איזו האם לי שלי אני הוא היא הם עד בין
    הנחה מסלול זהב כסף ארד מכבי מאוחדת כללית maccabi meuhedet clalit gold silver bronze discount
    the a an of to for in on at is are do does how much many what which my i me get with and or about
    טיפול טיפולים שירות שירותים בשנה""".split()
)
_WORD = re.compile(r"[a-z0-9]+|[\u0590-\u05ff]+")


def _norm_token(tok: str) -> str:
    # strip one/two Hebrew prefix letters and a plural suffix so "סתימה"/"סתימות"/"בסתימות" collide
    for _ in range(2):
        if len(tok) > 3 and tok[0] in "והבלמשכ":
            tok = tok[1:]
    for suf in ("ות", "ים", "ה"):
        if len(tok) > 4 and tok.endswith(suf):
            tok = tok[: -len(suf)]
            break
    if tok.endswith("s") and len(tok) > 4 and tok.isascii():
        tok = tok[:-1]
    return tok


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    h = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=4).digest(), "little")
    return h % dim, (1.0 if (h >> 31) & 1 else -1.0)


def mock_embedding(text: str, dim: int = MOCK_DIM) -> list[float]:
    """Deterministic feature-hashing vector (normalized words + light char trigrams).

    Lexical only — clearly labeled mock; it is NOT evidence of semantic retrieval quality (ADA 002 is used live).
    """
    vec = [0.0] * dim
    for raw in _WORD.findall(text.lower()):
        if raw in _STOP or len(raw) < 2:
            continue
        tok = _norm_token(raw)
        i, sign = _bucket("w:" + tok, dim)
        vec[i] += sign * 1.0
        padded = f"#{tok}#"
        for j in range(len(padded) - 2):
            i, sign = _bucket("c:" + padded[j : j + 3], dim)
            vec[i] += sign * 0.25
    n = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / n for v in vec]


_TEXT = {
    "en": {
        "confirmed": "Thank you — your details are confirmed. You can now ask about medical services for your plan.",
        "confirm_denied": "I can only finish after you explicitly confirm the details shown in the summary.",
        "review": "Please review the summary of your details below. Is everything correct, or would you like "
        "to change something?",
        "invalid": "Some details look invalid: ",
        "missing": "Could you please tell me your ",
        "generic": "How can I help you?",
        "order_assumed": "I saved the first number as your ID number and the second as your card number - tell me "
        "if it is the other way round.",
        "swap_failed": "I could not swap the two numbers. Please type the correct ID number and card number.",
        "no_info": "I could not find information about this in the knowledge base for your HMO and tier.",
        "qa_prefix": "[mock] According to the knowledge base for your plan —",
    },
    "he": {
        "confirmed": "תודה — הפרטים אושרו. אפשר לשאול עכשיו על שירותים רפואיים במסלול שלך.",
        "confirm_denied": "אוכל להמשיך רק לאחר אישור מפורש של הפרטים המוצגים בסיכום.",
        "review": "אנא עברו על סיכום הפרטים המוצג. האם הכול נכון, או שתרצו לתקן משהו?",
        "invalid": "חלק מהפרטים אינם תקינים: ",
        "missing": "אפשר בבקשה את ",
        "generic": "איך אפשר לעזור?",
        "order_assumed": "רשמתי את המספר הראשון כתעודת הזהות ואת השני כמספר הכרטיס - אם זה הפוך, אמרו לי.",
        "swap_failed": "לא הצלחתי להחליף בין המספרים. אנא כתבו את מספר תעודת הזהות ומספר הכרטיס הנכונים.",
        "no_info": "לא מצאתי מידע על כך בבסיס הידע עבור הקופה והמסלול שלך.",
        "qa_prefix": "[mock] לפי בסיס הידע עבור המסלול שלך —",
    },
}


def _t(locale: str, key: str) -> str:
    return _TEXT.get(locale, _TEXT["en"])[key]
