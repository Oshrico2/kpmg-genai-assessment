"""Typed native tools for the chat phases. Executed locally; results sent back to the model are value-free."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from services.chat.app import profile as pv
from shared.contracts.chat import ChatState, Confirmation, PresentationEvent, Profile, ReviewSnapshot
from shared.contracts.gateway import ToolDef
from shared.privacy.refs import TOKEN_RE, RefKind, RefMap, UnknownRefError

_STR = {"type": "string"}
UPDATE_TOOL = ToolDef(
    name="update_user_profile",
    description=(
        "Set or correct profile fields the user provided. Use the exact privacy reference tokens for names, "
        "ID, age and card number; normalized English values for hmo/tier/gender. Partial update: include ONLY the "
        "fields the user's latest message provides or corrects (or a still-missing field given earlier). Fields that "
        "are already valid keep their value unless the latest message corrects them."
    ),
    parameters={
        "type": "object",
        "properties": {
            "fields": {
                "type": "object",
                "properties": {
                    "firstName": _STR,
                    "lastName": _STR,
                    "idNumber": _STR,
                    "age": _STR,
                    "cardNumber": _STR,
                    "gender": {"type": "string", "enum": ["male", "female", "other"]},
                    "hmo": {"type": "string", "enum": ["maccabi", "meuhedet", "clalit"]},
                    "tier": {"type": "string", "enum": ["gold", "silver", "bronze"]},
                },
                "additionalProperties": False,
            }
        },
        "required": ["fields"],
        "additionalProperties": False,
    },
)
VALIDATE_TOOL = ToolDef(
    name="validate_user_profile",
    description="Return which profile fields are valid, invalid or missing (computed in code).",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)
REQUEST_CONFIRMATION_TOOL = ToolDef(
    name="request_confirmation",
    description="When all fields are valid: ask the app to show the user a read-only summary for review.",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)
SWAP_TOOL = ToolDef(
    name="swap_id_and_card_numbers",
    description=(
        "Exchange the stored ID number and HMO card number. Call it when the user says the two numbers were saved "
        "the wrong way round (e.g. 'it is the other way round', 'swap them', 'הפוך', 'תחליף ביניהם') without typing "
        "the numbers again."
    ),
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)
CONFIRM_TOOL = ToolDef(
    name="confirm_user_profile",
    description="Call only when the user's latest message explicitly approves the summary they were shown.",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)
SEARCH_TOOL = ToolDef(
    name="search_medical_services",
    description="Search the knowledge base (automatically limited to the user's HMO and tier).",
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string", "maxLength": 200}},
        "required": ["query"],
        "additionalProperties": False,
    },
)

COLLECT_TOOLS = [UPDATE_TOOL, VALIDATE_TOOL, SWAP_TOOL, REQUEST_CONFIRMATION_TOOL, CONFIRM_TOOL]
QA_TOOLS = [SEARCH_TOOL]
REF_FIELDS = {"firstName", "lastName", "idNumber", "age", "cardNumber"}
DIGIT_FIELDS = {"idNumber", "age", "cardNumber"}


class ToolProtocolError(ValueError):
    """Malformed/forbidden tool call from the model (unknown tool, bad JSON, unexpected keys)."""


@dataclass
class TurnContext:
    state: ChatState
    refmap: RefMap
    raw_user_message: str
    user_tokens: set[str]  # tokens minted from the user's own messages in this request
    events: list[PresentationEvent] = field(default_factory=list)
    applied_keys: set[str] = field(default_factory=set)  # idempotency within one request
    confirmed_now: bool = False
    reference_errors: int = 0  # objective "wrong reference" mistakes by the model (escalation signal)
    current_tokens: set[str] = field(default_factory=set)  # refs minted from the LATEST user message only
    profile_changed: bool = False  # any field updated during this request
    order_map: dict[str, str] = field(
        default_factory=dict
    )  # bare 9-digit ref -> field (check digit or asked order)
    order_assumed: set[str] = field(default_factory=set)  # refs whose field rests on the asked order alone


def parse_args(raw: str, allowed: set[str]) -> dict[str, Any]:
    try:
        args = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ToolProtocolError("invalid_json") from exc
    if not isinstance(args, dict):
        raise ToolProtocolError("args_not_object")
    extra = set(args) - allowed
    if extra:
        raise ToolProtocolError("unexpected_keys")
    return args


def _resolve(field_name: str, value: str, ctx: TurnContext) -> tuple[object | None, str | None]:
    """Resolve model output into a raw value, using ONLY refs minted from this request's user messages."""
    if not isinstance(value, str):
        return None, "not_string"
    value = value.strip()
    if field_name in ("hmo", "tier", "gender"):
        if TOKEN_RE.search(value):
            try:
                value = ctx.refmap.restore(value)
            except UnknownRefError:
                return None, "unknown_reference"
        check = pv.check_field(field_name, value)
        return check.value, check.reason

    tokens = TOKEN_RE.findall(value)
    if field_name in DIGIT_FIELDS:
        if len(tokens) != 1 or TOKEN_RE.sub("", value).strip():
            return None, "reference_required"
    if tokens:
        try:
            found = ctx.refmap.tokens_in(value)
        except UnknownRefError:
            return None, "unknown_reference"
        for tok in found:
            if tok not in ctx.user_tokens:
                return None, "unknown_reference"
            entry = ctx.refmap.get(tok)
            if field_name in DIGIT_FIELDS and entry.kind is not RefKind.DIGITS:
                return None, "wrong_reference_kind"
            if field_name in ("firstName", "lastName") and entry.kind is not RefKind.WORD:
                return None, "wrong_reference_kind"
        raw = ctx.refmap.restore(value)
    else:
        # A literal (unmasked) name is only accepted if it literally occurs in the user's own message.
        if field_name not in ("firstName", "lastName"):
            return None, "reference_required"
        if not re.search(r"(?<![\w])" + re.escape(value) + r"(?![\w])", ctx.raw_user_message, re.IGNORECASE):
            return None, "not_in_user_message"
        raw = value
    check = pv.check_field(field_name, raw)
    return check.value, check.reason


EXPECTED_DIGITS = {"idNumber": "9", "cardNumber": "9", "age": "1-3"}


def _digit_count(ctx: TurnContext, tok: str) -> int:
    return sum(c.isdigit() for c in ctx.refmap.get(tok).original)


def _stale_invalid_reference(
    field_name: str, value: object, reason: str | None, ctx: TurnContext
) -> dict | None:
    """Deterministic guard: the model re-used an OLDER reference whose value already fails validation (e.g. the
    rejected ID before the user's correction) while the latest message offers a fresh 9-digit reference."""
    if field_name not in ("idNumber", "cardNumber") or not reason or not isinstance(value, str):
        return None
    toks = [f"[[{k}{n}_{x}]]" for k, n, x in TOKEN_RE.findall(value)]
    if len(toks) != 1 or toks[0] in ctx.current_tokens or toks[0] not in ctx.refmap:
        return None
    candidates = sorted(
        t
        for t in ctx.current_tokens
        if t in ctx.refmap and ctx.refmap.get(t).kind is RefKind.DIGITS and _digit_count(ctx, t) == 9
    )
    if not candidates:
        return None
    return {
        "field": field_name,
        "reason": "stale_invalid_reference",
        "latest_message_references": candidates,
        "hint": "this reference comes from an earlier message and is invalid; the user's latest message "
        "contains new 9-digit reference(s) - use the one the user gave for this field",
    }


def _order_mismatch(field_name: str, value: object, ctx: TurnContext) -> dict | None:
    """Deterministic guard: bare 9-digit answers map to the ID / card fields in the order the assistant asked for them
    (only when that mapping is consistent and valid). Assigning such a reference to the other field is rejected with
    the expected field, so the model retries in the same turn."""
    if field_name not in ("idNumber", "cardNumber") or not isinstance(value, str):
        return None
    toks = [f"[[{k}{n}_{x}]]" for k, n, x in TOKEN_RE.findall(value)]
    if len(toks) != 1 or ctx.order_map.get(toks[0], field_name) == field_name:
        return None
    return {
        "field": field_name,
        "reason": "answer_order_mismatch",
        "expected_field": ctx.order_map[toks[0]],
        "hint": "the user answered your question with bare numbers in the order you asked; this reference answers "
        "the expected_field - retry with the references in that order",
    }


def _reference_hint(field_name: str, value: str, ctx: TurnContext) -> dict[str, Any] | None:
    """Value-free hint when the model probably picked the wrong reference (so it can retry correctly)."""
    if field_name not in EXPECTED_DIGITS or not isinstance(value, str):
        return None
    toks = TOKEN_RE.findall(value)
    if len(toks) != 1:
        return {"hint": "use exactly one digits reference for this field"}
    tok = f"[[{toks[0][0]}{toks[0][1]}_{toks[0][2]}]]"
    try:
        entry = ctx.refmap.get(tok)
    except UnknownRefError:
        return {"hint": "unknown reference; use one from the legend"}
    if entry.kind is not RefKind.DIGITS:
        return {"hint": "this reference is a word, not a number - use the number reference the user gave"}
    digits = sum(c.isdigit() for c in entry.original)
    expected = EXPECTED_DIGITS[field_name]
    ok = digits == 9 if expected == "9" else 1 <= digits <= 3
    if ok:
        return None
    return {
        "reference_digits": digits,
        "expected_digits": expected,
        "hint": "this reference has the wrong number of digits - check the legend and retry with the right one",
    }


SWAP_PAIRS = {
    "firstName": "lastName",
    "lastName": "firstName",
    "idNumber": "cardNumber",
    "cardNumber": "idNumber",
}


def _enum_mentioned(field_name: str, value: object, raw_message: str) -> bool:
    """True if the user's latest raw message names this enum value (any synonym, Hebrew prefixes allowed)."""
    table = {"hmo": pv.HMO_SYNONYMS, "tier": pv.TIER_SYNONYMS, "gender": pv.GENDER_SYNONYMS}[field_name]
    text = pv._clean(raw_message).lower()
    for synonym, norm in table.items():
        if norm != value or len(synonym) < 2:
            continue
        if re.search(r"(?<![\w])(?:[והבלמשכ]{1,2})?" + re.escape(synonym) + r"(?![\w])", text):
            return True
    return False


def from_latest_message(field_name: str, value: str, resolved: object, ctx: TurnContext) -> bool:
    """Did this proposed value come from the user's LATEST message (as opposed to an older history message)?"""
    if field_name in ("hmo", "tier", "gender"):
        return _enum_mentioned(field_name, resolved, ctx.raw_user_message)
    toks = [f"[[{k}{n}_{x}]]" for k, n, x in TOKEN_RE.findall(value)] if isinstance(value, str) else []
    if toks:
        return all(t in ctx.current_tokens for t in toks)
    literal = value.strip() if isinstance(value, str) else ""
    return bool(literal) and bool(
        re.search(r"(?<![\w])" + re.escape(literal) + r"(?![\w])", ctx.raw_user_message, re.IGNORECASE)
    )


def _kept(field_name: str, value: str, resolved: object, fields: dict, ctx: TurnContext) -> bool:
    """Preserve a validated field unless the user's latest message explicitly provides the new value.

    The model sees older messages too and sometimes re-sends a superseded reference (the age before a correction, the
    ID that was rejected earlier). Such a value never overwrites a currently valid field. Exception: swapping two
    stored values between paired fields (first/last name, ID/card) in the same call."""
    current = getattr(ctx.state.profile, field_name)
    if current in (None, "") or pv.check_field(field_name, current).reason is not None:
        return False  # missing/invalid: values from earlier messages may fill it (missing-field recovery)
    if resolved == current or from_latest_message(field_name, value, resolved, ctx):
        return False
    pair = SWAP_PAIRS.get(field_name)
    return not (pair and pair in fields and resolved == getattr(ctx.state.profile, pair))


def _status_payload(p: Profile) -> dict[str, Any]:
    st = pv.field_status(p)
    return {
        "missing": [f for f, s in st.items() if s == "missing"],
        "invalid_fields": [f for f, s in st.items() if s == "invalid"],
        "complete": all(s == "valid" for s in st.values()),
    }


def invalidate_review(state: ChatState, ctx: TurnContext) -> None:
    if state.review or state.confirmation or state.phase == "review":
        ctx.events.append(PresentationEvent(type="profile_invalidated", revision=state.profileRevision))
    state.review = None
    state.confirmation = None
    if state.phase == "review":
        state.phase = "collect"


def execute_collect_tool(name: str, raw_args: str, ctx: TurnContext, sign_fn) -> dict[str, Any]:
    state = ctx.state
    if name == "update_user_profile":
        args = parse_args(raw_args, {"fields"})
        fields = args.get("fields")
        if not isinstance(fields, dict):
            raise ToolProtocolError("fields_not_object")
        unknown = set(fields) - set(pv.FIELDS)
        if unknown:
            raise ToolProtocolError("unknown_field")
        updated, invalid, kept = [], [], []
        new_profile = state.profile.model_copy()
        for f, v in fields.items():
            key = f"{f}={v}"
            if key in ctx.applied_keys:  # duplicate call within this request: idempotent
                continue
            value, reason = _resolve(f, v, ctx)
            if _kept(f, v, value, fields, ctx):
                kept.append(
                    f
                )  # validated value stays; not reported as invalid (it is not the user's new input)
                continue
            stale = _order_mismatch(f, v, ctx) or _stale_invalid_reference(f, v, reason, ctx)
            if stale:
                ctx.reference_errors += 1
                invalid.append(stale)
                continue
            if reason:
                item: dict[str, Any] = {"field": f, "reason": reason}
                hint = _reference_hint(f, v, ctx)
                if hint:
                    item.update(hint)
                    ctx.reference_errors += 1
                invalid.append(item)
                continue
            if getattr(new_profile, f) != value:
                setattr(new_profile, f, value)
                updated.append(f)
            ctx.applied_keys.add(key)
        if updated:
            state.profile = new_profile
            state.profileRevision += 1
            ctx.profile_changed = True
            invalidate_review(state, ctx)
        result: dict[str, Any] = {"ok": True, "updated": updated, "invalid": invalid}
        if kept:
            result["kept"] = kept
            result["kept_note"] = (
                "not changed: these fields already hold a validated value and the proposed value is not from the "
                "user's latest message. Do not mention this to the user."
            )
        result.update(_status_payload(state.profile))
        assumed = [
            f
            for f in ("idNumber", "cardNumber")
            if f in updated and any(tok in str(fields.get(f, "")) for tok in ctx.order_assumed)
        ]
        if len(assumed) == 2:
            result["order_assumed"] = assumed
            result["order_assumed_note"] = (
                "The two 9-digit numbers were given without labels and were stored in the order you asked for them. "
                "Tell the user in one short sentence which number you saved as the ID number and which as the card "
                "number (say 'the first' / 'the second', never a reference token) so they can say if it is the "
                "other way round. If they say so, call swap_id_and_card_numbers."
            )
        if invalid:
            result["note"] = (
                "internal feedback: never show reference tokens, digit counts or reason codes to the user; "
                "explain in plain words (ID: exactly 9 digits; card: exactly 9 digits; age: 0-120; only for the "
                "reason checksum_failed: the ID's check digit is not valid)."
            )
        return result

    if name == "validate_user_profile":
        parse_args(raw_args, set())
        return {"ok": True, **_status_payload(state.profile)}

    if name == "swap_id_and_card_numbers":
        parse_args(raw_args, set())
        old_id, old_card = state.profile.idNumber, state.profile.cardNumber
        if not (old_id and old_card):
            return {
                "ok": False,
                "reason": "both_numbers_must_be_stored_first",
                **_status_payload(state.profile),
            }
        if "swap" in ctx.applied_keys or old_id == old_card:  # idempotent within one request
            return {"ok": True, "updated": [], **_status_payload(state.profile)}
        new_id, new_card = pv.check_field("idNumber", old_card), pv.check_field("cardNumber", old_id)
        if new_id.reason or new_card.reason:  # strict mode: the other number is not a valid ID number
            return {
                "ok": False,
                "reason": "swapped_values_invalid",
                "invalid": [
                    {"field": f, "reason": c.reason}
                    for f, c in (("idNumber", new_id), ("cardNumber", new_card))
                    if c.reason
                ],
                "note": "nothing was changed; ask the user to type the correct number(s)",
            }
        state.profile = state.profile.model_copy(
            update={"idNumber": new_id.value, "cardNumber": new_card.value}
        )
        state.profileRevision += 1
        ctx.profile_changed = True
        ctx.applied_keys.add("swap")
        invalidate_review(state, ctx)
        return {"ok": True, "updated": ["idNumber", "cardNumber"], **_status_payload(state.profile)}

    if name == "request_confirmation":
        parse_args(raw_args, set())
        status = _status_payload(state.profile)
        if not status["complete"]:
            return {"ok": False, "reason": "profile_incomplete", **status}
        state.phase = "review"
        state.review = ReviewSnapshot(revision=state.profileRevision)
        ctx.events.append(PresentationEvent(type="show_review", revision=state.profileRevision))
        return {"ok": True, "shown_to_user": True}

    if name == "confirm_user_profile":
        parse_args(raw_args, set())
        if state.phase != "review" or state.review is None or state.review.revision != state.profileRevision:
            return {"ok": False, "reason": "summary_not_shown_for_current_details"}
        if not pv.is_complete(state.profile):
            return {"ok": False, "reason": "profile_incomplete"}
        if not pv.is_explicit_affirmation(ctx.raw_user_message):
            return {"ok": False, "reason": "explicit_confirmation_required"}
        confirm_state(state, ctx, sign_fn)
        return {"ok": True, "phase": "qa"}

    raise ToolProtocolError("unknown_tool")


def confirm_state(state: ChatState, ctx: TurnContext, sign_fn) -> None:
    state.phase = "qa"
    state.review = None
    state.confirmation = Confirmation(revision=state.profileRevision, token=sign_fn(state))
    ctx.confirmed_now = True
    ctx.events.append(PresentationEvent(type="phase_changed", phase="qa", revision=state.profileRevision))
