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
from shared.privacy.refs import TOKEN_RE, RefMap, UnknownRefError
from shared.privacy.text_sanitizer import COLLECT_POLICY, QA_POLICY, sanitize_text
from shared.privacy.vocabulary import MEDICAL_TERMS_EN, get_vocabulary

logger = logging.getLogger("chat")
PROMPTS = Path(__file__).parent / "prompts"
COLLECT_PROMPT_VERSION = "collect_user_v1"
QA_PROMPT_VERSION = "qa_v1"
MAX_COLLECT_ROUNDS = 4
MAX_QA_ROUNDS = 2
NUM_RE = re.compile(r"\d+(?:[.,]\d+)?%?")

TEXT = {
    "en": {
        "confirmed": "Thank you — your details are confirmed. You can now ask about medical services in your plan.",
        "stale_review": "Your details changed since the summary was shown. Please review the updated summary.",
        "rephrase": "Sorry, I could not process that. Could you rephrase?",
        "fallback_intro": "Here is what the knowledge base says for your plan:",
        "no_info": "I could not find this in the assignment knowledge base for your HMO and tier.",
        "reconfirm": "Please review and confirm your details again before we continue.",
    },
    "he": {
        "confirmed": "תודה — הפרטים אושרו. אפשר לשאול עכשיו על שירותים רפואיים במסלול שלך.",
        "stale_review": "הפרטים השתנו מאז שהוצג הסיכום. אנא עברו על הסיכום המעודכן.",
        "rephrase": "מצטער, לא הצלחתי לעבד את ההודעה. אפשר לנסח מחדש?",
        "fallback_intro": "זה מה שמופיע בבסיס הידע עבור המסלול שלך:",
        "no_info": "לא מצאתי מידע על כך בבסיס הידע של המטלה עבור הקופה והמסלול שלך.",
        "reconfirm": "אנא עברו שוב על הפרטים ואשרו אותם לפני שנמשיך.",
    },
}


ID_CUES = {"id", "ת.ז", "תז", 'ת"ז', "ת״ז", "זהות", "תעודת", "teudat"}
CARD_CUES = {"card", "כרטיס", "הכרטיס"}
AGE_CUES_BEFORE = {"age", "aged", "גיל", "בגיל", "הגיל", "בן", "בת", "i'm", "im", "am"}
AGE_CUES_AFTER = {"years", "year", "yrs", "old", "שנים", "שנה"}
TIER_CUES = {"tier", "plan", "level", "membership", "מסלול", "במסלול", "רמת", "ביטוח"}
GENDER_WORDS = {"male", "female", "man", "woman", "זכר", "נקבה", "גבר", "אישה", "אשה"}
NEGATIONS = {"not", "no", "isn't", "never", "לא", "אינני", "איני", "אינו"}


def _plain(word: str) -> str:
    return word.lower().strip(".'\"״׳")


def unapplied_user_values(current: str, refmap: RefMap, state: ChatState) -> str | None:
    """Deterministic validation after a collection turn.

    Detects values the user explicitly gave in the latest (sanitized) message — HMO / tier / gender words, an age
    reference with an age cue, ID / card references with their cue — that pass validation but were NOT stored. Skips
    negated mentions ("not Maccabi") and fields with conflicting values. Returns a value-free note (normalized enum
    names and opaque references only) listing every such field, or None."""
    text = current.split("\n(references:", 1)[0]  # the user's own text only, never the inline legend
    words = re.findall(r"\[\[[WDET]\d+_[a-z0-9]{4}\]\]|[^\s,;:!?()]+", text)
    found: dict[str, set[str]] = {}

    def negated(i: int) -> bool:  # only the immediately preceding word ("not maccabi", "לא מכבי")
        return i > 0 and _plain(words[i - 1]) in NEGATIONS

    def near(i: int, cues: set[str], before: int, after: int) -> bool:
        idx = [*range(max(0, i - before), i), *range(i + 1, min(len(words), i + 1 + after))]
        return any(_plain(words[j]) in cues for j in idx)

    for i, w in enumerate(words):
        if TOKEN_RE.fullmatch(w):
            if w not in refmap or refmap.get(w).kind.value != "D":
                continue
            digits = "".join(c for c in refmap.get(w).original if c.isdigit())
            if len(digits) == 9:
                field_name = None
                for back in range(1, 7):  # nearest cue before, never across another reference
                    if i - back < 0 or TOKEN_RE.fullmatch(words[i - back]):
                        break
                    prev = _plain(words[i - back])
                    if prev in CARD_CUES:
                        field_name = "cardNumber"
                        break
                    if prev in ID_CUES or prev.endswith("ת.ז"):
                        field_name = "idNumber"
                        break
                if field_name and pv.check_field(field_name, digits).reason is None:
                    if getattr(state.profile, field_name) != digits:
                        found.setdefault(field_name, set()).add(w)
            elif 1 <= len(digits) <= 3 and (near(i, AGE_CUES_BEFORE, 2, 0) or near(i, AGE_CUES_AFTER, 0, 2)):
                if pv.check_age(digits).reason is None and state.profile.age != int(digits):
                    found.setdefault("age", set()).add(w)
            continue
        if negated(i):
            continue
        lw = _plain(w)
        hmo = pv.check_field("hmo", lw)
        if hmo.reason is None:
            found.setdefault("hmo", set()).add(str(hmo.value))
            continue
        tier = pv.check_field("tier", lw)
        if tier.reason is None and (
            near(i, TIER_CUES, 3, 3)
            or any(
                pv.check_field("hmo", _plain(words[j])).reason is None
                for j in range(max(0, i - 2), min(len(words), i + 3))
                if j != i
            )
        ):
            found.setdefault("tier", set()).add(str(tier.value))
            continue
        if lw in GENDER_WORDS:
            found.setdefault("gender", set()).add(str(pv.check_field("gender", lw).value))

    lines = []
    for field_name in ("idNumber", "cardNumber", "age", "hmo", "tier", "gender"):
        values = found.get(field_name)
        if not values or len(values) != 1:
            continue  # absent or conflicting -> leave it to the model
        value = next(iter(values))
        if field_name in ("hmo", "tier", "gender") and getattr(state.profile, field_name) == value:
            continue
        lines.append(f"- {field_name}: {value}")
    if not lines:
        return None
    return (
        "VALIDATION (code): the user's latest message contains these values that are NOT stored in the profile:\n"
        + "\n".join(lines)
        + "\nIf the user is providing or correcting them, call update_user_profile now with ALL of them "
        "(use the exact references / normalized values shown)."
    )


unapplied_labeled_identifiers = unapplied_user_values  # backwards-compatible name


def _with_inline_legend(text: str, refmap: RefMap) -> str:
    """Append a value-free note right after the message: which digit references have how many digits."""
    notes = []
    for tok in dict.fromkeys(m.group(0) for m in TOKEN_RE.finditer(text)):
        entry = refmap.get(tok)
        if entry.kind.value == "D":
            notes.append(f"{tok}={sum(c.isdigit() for c in entry.original)} digits")
    return text + (f"\n(references: {', '.join(notes)})" if notes else "")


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
        if state.phase in ("collect", "review"):
            reply = await self._collect_turn(state, message, locale, events)
        else:
            reply, sources = await self._qa_turn(state, message, locale)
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
            text = sanitize_text(
                h.content, refmap, vocab, policy=COLLECT_POLICY, known_values=known, provenance=prov
            )
            if h.role == "user":
                user_tokens.update(m.group(0) for m in TOKEN_RE.finditer(text))
                text = _with_inline_legend(text, refmap)
            hist_msgs.append(Message(role=h.role, content=text))
        current = sanitize_text(
            message, refmap, vocab, policy=COLLECT_POLICY, known_values=known, provenance="user:cur"
        )
        user_tokens.update(m.group(0) for m in TOKEN_RE.finditer(current))
        current = _with_inline_legend(current, refmap)

        current_tokens = {m.group(0) for m in TOKEN_RE.finditer(current)}
        ctx = TurnContext(
            state=state,
            refmap=refmap,
            raw_user_message=message,
            user_tokens=user_tokens,
            events=events,
            current_tokens=current_tokens,
        )
        context = {
            "phase": state.phase,
            "locale": locale,
            "field_status": pv.field_status(state.profile),
            "review_shown": state.phase == "review",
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
        for round_no in range(MAX_COLLECT_ROUNDS + 1):  # +1 reserved for the deterministic validation guard
            if round_no == MAX_COLLECT_ROUNDS and not guard_used:
                break
            route = RouteHint()
            if protocol_errors and not escalated:
                route, escalated = RouteHint(escalate=True, escalation_reason="tool_protocol_error"), True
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
                pending = None if guard_used else unapplied_user_values(current, refmap, state)
                if pending:
                    # Deterministic validation: a labelled, valid 9-digit identifier in the latest message was not
                    # stored. Give the model ONE more round with the exact finding (it still makes the update).
                    guard_used = True
                    self.metrics.record(
                        "tool", tool_name="validation_guard", tool_result="triggered", mode=self.mode
                    )
                    messages.append(Message(role="assistant", content=resp.content or ""))
                    messages.append(Message(role="system", content=pending))
                    continue
                return self._restore_reply(resp.content or TEXT[locale]["rephrase"], refmap)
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
        return TEXT[locale]["rephrase"]

    # ------------------------------------------------------------------ Q&A
    async def _qa_turn(self, state: ChatState, message: str, locale: str) -> tuple[str, list[SourceRef]]:
        if self.index is None:
            raise ServiceError(ErrorCode.INDEX_MISSING, "knowledge index not built")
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

        # Retrieval query: current question (+ previous question for short follow-ups), refs removed.
        query = TOKEN_RE.sub(" ", question)
        prev_user = [m.content for m in hist_msgs if m.role == "user"]
        if prev_user and len(query.split()) < 6:
            query = TOKEN_RE.sub(" ", prev_user[-1] or "") + " " + query
        hits = await self._retrieve(query, hmo, tier, refmap, state)
        allowed: dict[str, Hit] = {h.record["id"]: h for h in hits}

        complexity = "complex" if (len(message.split()) > 30 or message.count("?") > 1) else "routine"
        context = {
            "locale": locale,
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
        answer, cited = "", []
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
            answer, cited = self._parse_answer(resp.content)
            if self._grounded(answer, cited, allowed):
                break
            self.metrics.record("qa_grounding", reason="ungrounded", mode=self.mode, escalated=escalated)
            if escalated:
                answer, cited = "", []
                break
            escalated = True
            messages.append(
                Message(
                    role="system",
                    content=(
                        "Your previous answer was rejected: it cited sources that were not provided or contained numbers "
                        "not present in the cited sources. Answer again strictly from the sources."
                    ),
                )
            )
        if not answer:
            answer, cited = self._fallback_answer(hits, locale)
        answer = self._restore_reply(answer, refmap)
        refs = [
            SourceRef(
                id=i,
                file=allowed[i].record["file"],
                category=allowed[i].record["category"],
                service=allowed[i].record["service"],
                hmo=allowed[i].record["hmo"],
                tier=allowed[i].record["tier"],
                score=allowed[i].score,
            )
            for i in cited
            if i in allowed
        ]
        return answer, refs

    async def _retrieve(self, query: str, hmo: str, tier: str, refmap: RefMap, state: ChatState) -> list[Hit]:
        assert self.index is not None
        if not query.strip():
            return []
        self._origin_guard(query, refmap, state)
        emb = await self.gateway.embed(EmbeddingRequest(purpose=EmbeddingPurpose.QUERY, inputs=[query]))
        if emb.mode != self.index.mode:
            raise ServiceError(
                ErrorCode.INDEX_MISSING,
                f"index built in {self.index.mode} mode but gateway is {emb.mode}; rebuild index",
            )
        threshold = self.s.rag_threshold_live if emb.mode == "live" else self.s.rag_threshold_mock
        hits = self.index.search(
            emb.vectors[0], hmo=hmo, tier=tier, top_k=self.s.rag_top_k, threshold=threshold
        )
        self.metrics.record(
            "rag", rag_results=len(hits), rag_top_score=hits[0].score if hits else None, mode=self.mode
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
            "kind": r["kind"],
            "benefit": r["benefit"],
            "text": r["text"],
        }

    @staticmethod
    def _parse_answer(content: str | None) -> tuple[str, list[str]]:
        if not content:
            return "", []
        try:
            data = json.loads(content)
            if isinstance(data, dict):
                ids = data.get("source_ids") or []
                return str(data.get("answer", "")), [str(i) for i in ids if isinstance(i, str)][:6]
        except json.JSONDecodeError:
            pass
        return content, []

    @staticmethod
    def _grounded(answer: str, cited: list[str], allowed: dict[str, Hit]) -> bool:
        if not answer.strip():
            return False
        if any(c not in allowed for c in cited):
            return False
        numbers = {n.rstrip("%") for n in NUM_RE.findall(TOKEN_RE.sub(" ", answer))}
        if numbers:
            if not cited:
                return False
            corpus = " ".join(allowed[c].record["text"] for c in cited)
            corpus_numbers = {n.rstrip("%") for n in NUM_RE.findall(corpus)}
            if not numbers <= corpus_numbers:
                return False
        return True

    @staticmethod
    def _fallback_answer(hits: list[Hit], locale: str) -> tuple[str, list[str]]:
        benefit_hits = [h for h in hits if h.record["kind"] in ("benefit", "contact")][:3]
        if not benefit_hits:
            return TEXT[locale]["no_info"], []
        lines = [f"• {h.record['service']}: {h.record['benefit']}" for h in benefit_hits]
        return TEXT[locale]["fallback_intro"] + "\n" + "\n".join(lines), [
            h.record["id"] for h in benefit_hits
        ]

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
        self.mode = resp.mode
        return resp

    @staticmethod
    def _restore_reply(text: str, refmap: RefMap) -> str:
        """Restore this request's refs for display to the same user; drop unknown/forged tokens."""

        def sub(m: re.Match[str]) -> str:
            try:
                return refmap.get(m.group(0)).original
            except UnknownRefError:
                return ""

        return TOKEN_RE.sub(sub, text).strip()
