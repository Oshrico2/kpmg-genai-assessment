"""Fail-closed outbound privacy guard. Runs on the FINAL serialized provider payload.

Used twice: in the origin service (with the request's known sensitive values) and again in the AI Gateway (pattern
and canary checks only, because the Gateway never sees raw values). Any finding blocks the call; a scanner exception
also blocks the call. Findings contain only categories, never the matched text.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from shared.contracts.errors import ErrorCode, ServiceError
from shared.privacy.israeli_id import is_valid_israeli_id
from shared.privacy.public_allowlist import PUBLIC_DIGIT_STRINGS
from shared.privacy.refs import TOKEN_RE

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# digit groups separated by single spaces/dashes (phone, ID, card formats)
LONG_DIGITS_RE = re.compile(r"(?<!\d)\d(?:\d|[\- ](?=\d)){6,30}(?!\d)")
# a run of digits allowing single separators (space, dash, dot, slash) between them
DIGIT_RUN_RE = re.compile(r"\d(?:[\s\-./]?\d)*")
DEFAULT_CANARY_PREFIXES = ("CANARY", "קנרית")


@dataclass(frozen=True)
class Finding:
    category: str


class PrivacyBlockedError(ServiceError):
    def __init__(self, categories: list[str]):
        super().__init__(ErrorCode.PRIVACY_BLOCKED, detail=",".join(sorted(set(categories))))
        self.categories = sorted(set(categories))


def _norm_digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


def scan(
    payload: str,
    *,
    sensitive_values: Iterable[str] = (),
    canaries: Iterable[str] = (),
    canary_prefixes: tuple[str, ...] = DEFAULT_CANARY_PREFIXES,
) -> list[Finding]:
    findings: list[Finding] = []
    text = TOKEN_RE.sub(" ", payload)  # server-minted refs are safe by construction

    if EMAIL_RE.search(text):
        findings.append(Finding("email"))
    for m in LONG_DIGITS_RE.finditer(text):
        digits = _norm_digits(m.group(0))
        if digits in PUBLIC_DIGIT_STRINGS:
            continue
        findings.append(Finding("israeli_id" if is_valid_israeli_id(digits) else "long_digit_sequence"))
    lowered = text.lower()
    for prefix in canary_prefixes:
        if prefix.lower() in lowered:
            findings.append(Finding("canary"))
    for c in canaries:
        if c and c.lower() in lowered:
            findings.append(Finding("canary"))
    digit_runs = [_norm_digits(m.group(0)) for m in DIGIT_RUN_RE.finditer(text)]
    for value in sensitive_values:
        v = (value or "").strip()
        if len(v) < 2:
            continue
        if v.isdigit():
            if len(v) >= 4 and any(v in run for run in digit_runs):
                findings.append(Finding("known_value"))
        elif re.search(r"(?<![\w])" + re.escape(v.lower()) + r"(?![\w])", lowered):
            findings.append(Finding("known_value"))
    return findings


def dynamic_projection(obj) -> str:
    """Only request-specific content (everything except static system prompts). Used for known-value checks so
    that a user's name that is also an ordinary word ("User", "Rose") does not match the static prompt text."""
    parts: list[str] = []
    for m in getattr(obj, "messages", []) or []:
        if m.role == "system" and not (m.content or "").startswith(("CONTEXT_JSON:", "DOCUMENT_JSON:")):
            continue
        if m.content:
            parts.append(m.content)
        for tc in m.tool_calls or []:
            parts.append(tc.arguments)
    parts.extend(getattr(obj, "inputs", None) or [])
    return "\n".join(parts)


def enforce_request(obj, sensitive_values=()) -> None:
    """Pattern/canary checks on everything the model reads + known-value checks on request-specific content."""
    enforce(content_projection(obj))
    if sensitive_values:
        enforce(dynamic_projection(obj), sensitive_values=sensitive_values)


def content_projection(obj) -> str:
    """Text the model will actually read: message contents, tool arguments and tool definitions.

    Protocol identifiers (tool-call ids, request ids) are excluded: they are random and not user data, and their
    digits would otherwise cause false blocks.
    """
    parts: list[str] = []
    for m in getattr(obj, "messages", []) or []:
        if m.content:
            parts.append(m.content)
        for tc in m.tool_calls or []:
            parts.append(tc.name)
            parts.append(tc.arguments)
    for t in getattr(obj, "tools", None) or []:
        parts.append(t.model_dump_json())
    for text in getattr(obj, "inputs", None) or []:
        parts.append(text)
    if getattr(obj, "response_format", None):
        import json

        parts.append(json.dumps(obj.response_format, ensure_ascii=False))
    return "\n".join(parts)


def enforce(payload: str, **kwargs) -> None:
    """Raise PrivacyBlockedError on any finding. A scanner failure is treated as a block (fail closed)."""
    try:
        findings = scan(payload, **kwargs)
    except Exception as exc:
        raise PrivacyBlockedError(["scanner_error"]) from exc
    if findings:
        raise PrivacyBlockedError([f.category for f in findings])
