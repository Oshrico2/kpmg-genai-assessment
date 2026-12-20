"""Part 1 pipeline: OCR -> safe document -> LLM mapping -> evidence-checked restore -> validation (+1 escalation)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from services.extraction.app.document import SafeDocument, build_safe_document
from services.extraction.app.ocr.layout import Layout
from services.extraction.app.validation import restore_with_evidence
from shared.contracts.errors import ErrorCode, ServiceError
from shared.contracts.extraction import (
    CanonicalForm,
    FieldReport,
    FieldStatus,
    ValidationReport,
    get_leaf,
    set_leaf,
)
from shared.contracts.gateway import GatewayChatRequest, GatewayChatResponse, Message, Purpose, RouteHint
from shared.forms.form283 import (
    ANCHORS,
    DATE_FIELDS,
    _candidate,
    _find_label,
    _norm_label,
    _segments,
    output_json_schema,
)
from shared.gateway_client import GatewayClient
from shared.observability.logging import log_event
from shared.privacy import guard
from shared.privacy.refs import TOKEN_RE, RefKind, RefMap
from shared.privacy.vocabulary import get_vocabulary

logger = logging.getLogger("extraction")
PROMPT_VERSION = "extract_v3"
DENSE_FORM_VALUE_SEGMENTS = -1  # was 15 (dense->4o); measured: mini escalated on 6/6 sparse forms
PROMPT = (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md").read_text(encoding="utf-8")


# Single-cell fields of the personal-details table: each value sits directly under its own printed column header.
# (Free-text rows are excluded on purpose - their nearest label above is often the label of the previous row.)
TABLE_FIELDS = (
    "lastName",
    "firstName",
    "idNumber",
    "address.street",
    "address.houseNumber",
    "address.entrance",
    "address.apartment",
    "address.city",
    "address.postalCode",
    "landlinePhone",
    "mobilePhone",
)


@dataclass
class Attempt:
    response: GatewayChatResponse | None
    data: dict[str, Any] | None
    reports: dict[str, FieldReport] | None
    schema_ok: bool
    conflicts: list[tuple[str, str, str]] | None = (
        None  # (field used, column header above the value, its field)
    )

    def score(self) -> float:
        if not self.schema_ok or self.reports is None:
            return -1e9
        filled = sum(
            r.status in (FieldStatus.EXTRACTED, FieldStatus.EXTRACTED_WITH_WARNING)
            for r in self.reports.values()
        )
        rejected = sum(r.status is FieldStatus.REJECTED_UNSUPPORTED for r in self.reports.values())
        return filled - 2 * rejected


def _parse(content: str | None) -> dict[str, Any] | None:
    if not content:
        return None
    try:
        data = json.loads(content)
        return CanonicalForm.model_validate(data).model_dump()
    except (json.JSONDecodeError, ValidationError, TypeError):
        return None


def unmapped_evidence(doc: SafeDocument, reports: dict[str, FieldReport]) -> list[str]:
    """Empty anchored fields that have an unused value segment in their expected position -> worth escalating."""
    used = {t for r in reports.values() for t in r.evidence_refs}
    doc_json = json.loads(doc.to_message().split(":", 1)[1])
    segs = [s for s in _segments(doc_json) if not any(t in used for t in s["text"].split())]
    missing = []
    for path, (phrase, direction) in ANCHORS.items():
        leaves = [f"{path}.day", f"{path}.month", f"{path}.year"] if path in DATE_FIELDS else [path]
        if any(reports[leaf].status is not FieldStatus.EMPTY_NO_EVIDENCE for leaf in leaves):
            continue
        label = _find_label(segs, phrase)
        if label and _candidate(segs, label, direction, set()):
            missing.append(path)
    return missing


def _header_field(label: str) -> str | None:
    """The table field whose printed column header is ``label`` ("מס׳ בית" -> address.houseNumber)."""
    words = {_norm_label(w) for w in label.split()}
    for path in TABLE_FIELDS:
        if all(_norm_label(w) in words for w in ANCHORS[path][0].split()):
            return path
    return None


def label_conflicts(doc: SafeDocument, proposed: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Table values the model mapped to a field although they are printed under ANOTHER field's column header
    (e.g. the apartment number under "דירה" returned as the entrance). Geometry only; value-free."""
    above = {tok: seg.near.get("above", "") for seg in doc.segments for tok in seg.refs}
    out = []
    for path in TABLE_FIELDS:
        raw = get_leaf(proposed, path)
        for m in TOKEN_RE.finditer(raw if isinstance(raw, str) else ""):
            header = above.get(m.group(0), "")
            owner = _header_field(header) if header else None
            if owner and owner != path:
                out.append((path, header, owner))
                break
    return out


def drop_duplicated_references(doc: SafeDocument, proposed: dict[str, Any]) -> list[str]:
    """One printed value fills one table cell. When the model returns the SAME OCR reference in two table fields, the
    reference stays in the field of its own column header and is removed from the other one (live finding: the
    apartment number also returned as the entrance). Returns the paths that lost a reference.

    Deliberately narrow, so that no legitimate value is lost: a reference is removed only if (1) it is printed under
    the column header of another table field AND (2) that other field already holds this very reference. Each OCR
    occurrence has its own reference, so two cells that really contain the same text are never affected, and a value
    that merely sits under another header (not duplicated) is left to the corrective round and the warning."""
    above = {tok: seg.near.get("above", "") for seg in doc.segments for tok in seg.refs}
    changed = []
    for path in TABLE_FIELDS:
        raw = get_leaf(proposed, path)
        if not isinstance(raw, str):
            continue
        kept = raw
        for tok in [m.group(0) for m in TOKEN_RE.finditer(raw)]:
            header = above.get(tok, "")
            owner = _header_field(header) if header else None
            owner_raw = get_leaf(proposed, owner) if owner and owner != path else None
            if isinstance(owner_raw, str) and tok in owner_raw:
                kept = kept.replace(tok, " ")
        if kept != raw:
            set_leaf(proposed, path, " ".join(kept.split()))
            changed.append(path)
    return changed


def _rejected(a: Attempt) -> int:
    return sum(r.status is FieldStatus.REJECTED_UNSUPPORTED for r in (a.reports or {}).values())


def _select(attempts: list[Attempt]) -> Attempt:
    """Prefer the escalated (stronger) attempt unless it is schema-invalid or has more evidence rejections.
    Never prefer an attempt merely because it filled more fields (that would reward false fills)."""
    first = attempts[0]
    if len(attempts) == 1:
        return first
    second = attempts[-1]
    if second.schema_ok and (not first.schema_ok or _rejected(second) <= _rejected(first)):
        return second
    return first if first.schema_ok else second


class Extractor:
    def __init__(self, gateway: GatewayClient, metrics, strategy: str = "smart"):
        self.gateway = gateway
        self.metrics = metrics
        self.strategy = strategy  # "smart" in production; mini_only / full_only for model-comparison evals

    async def _attempt(
        self, doc: SafeDocument, refmap: RefMap, route: RouteHint, note: str | None = None
    ) -> Attempt:
        route = route.model_copy(update={"strategy": self.strategy})
        req = GatewayChatRequest(
            purpose=Purpose.EXTRACT,
            prompt_version=PROMPT_VERSION,
            route=route,
            max_output_tokens=1500,
            response_format=output_json_schema(),
            messages=[
                Message(role="system", content=PROMPT),
                Message(role="user", content=doc.to_message()),
                *([Message(role="system", content=note)] if note else []),
            ],
        )
        # Known-value check: all digit values; words only when rare (names, places). Common words such as "from"
        # also occur in the English prompt and would cause false blocks — they are masked regardless.
        vocab = get_vocabulary()
        sensitive = [
            e.original
            for e in refmap.entries()
            if (e.kind is RefKind.DIGITS and len(e.original) >= 4)
            or (e.kind is RefKind.WORD and len(e.original) >= 3 and not vocab.is_allowed(e.original))
        ]
        guard.enforce_request(req, sensitive_values=sensitive)
        resp = await self.gateway.chat(req)
        proposed = _parse(resp.content)
        if proposed is None:
            return Attempt(resp, None, None, schema_ok=False)
        duplicated = drop_duplicated_references(doc, proposed)
        data, reports = restore_with_evidence(
            proposed, refmap, doc.checkboxes, doc.ref_confidence, doc.segment_words()
        )
        for path in duplicated:  # visible to the reviewer: the model's value for this field was not accepted
            rep = reports[path]
            rep.warnings.append("duplicate_of_other_column")
            if rep.status is FieldStatus.EMPTY_NO_EVIDENCE:
                rep.status = FieldStatus.REJECTED_UNSUPPORTED
        return Attempt(resp, data, reports, schema_ok=True, conflicts=label_conflicts(doc, proposed))

    async def extract(self, layout: Layout) -> tuple[dict[str, Any], ValidationReport, str]:
        refmap = RefMap()
        doc = build_safe_document(layout, refmap)
        value_segments = sum(1 for s in doc.segments if s.kind != "label")
        # Measured policy (live eval, 12 docs): on densely filled forms mini almost always needed escalation, so smart
        # routing cost mini+4o for 4o quality. Dense forms therefore start on 4o; sparse forms stay on mini.
        # Second measurement (final live run, 15 docs): every sparse form that started on mini escalated (6/6) and
        # the GPT-4o attempt was selected each time, so mini added a call and latency without changing the output.
        # Extraction therefore routes to GPT-4o for all forms; mini remains available via strategy=mini_only.
        complexity = "complex" if value_segments > DENSE_FORM_VALUE_SEGMENTS else "routine"

        first = await self._attempt(doc, refmap, RouteHint(complexity=complexity))  # type: ignore[arg-type]
        attempts = [first]
        reason = None
        if not first.schema_ok:
            reason = "schema_invalid"
        else:
            assert first.reports is not None
            if any(
                r.status is FieldStatus.REJECTED_UNSUPPORTED for r in first.reports.values()
            ) or unmapped_evidence(doc, first.reports):
                reason = "evidence_unmapped"
        first_model = first.response.model_alias if first.response else ""
        if reason and self.strategy == "smart" and first_model == "mini":  # escalate only upward
            try:
                attempts.append(
                    await self._attempt(doc, refmap, RouteHint(escalate=True, escalation_reason=reason))
                )
            except ServiceError as exc:
                log_event(logger, "escalation_failed", logging.WARNING, error_code=exc.code.value)
        best = _select(attempts)
        if best.schema_ok and best.conflicts and self.strategy == "smart":
            # Deterministic cross-check: a table value was mapped to a field although it is printed under another
            # field's column header. The model gets ONE corrective round with the exact finding (it still does the
            # mapping); the attempt with fewer such conflicts is kept.
            reason = "label_conflict"
            note = (
                "CHECK (code): your mapping contradicts the printed column headers. "
                + " ".join(
                    f'The value you returned in "{used}" is printed under the column header "{header}", which is '
                    f'the header of "{owner}".'
                    for used, header, owner in best.conflicts
                )
                + " Map every value of the personal-details table to the field of its own column header "
                "(near_labels.above) and return the complete JSON object again."
            )
            try:
                retry = await self._attempt(doc, refmap, RouteHint(complexity=complexity), note)  # type: ignore[arg-type]
                attempts.append(retry)
                if retry.schema_ok and len(retry.conflicts or []) < len(best.conflicts):
                    best = retry
            except ServiceError as exc:
                log_event(logger, "label_conflict_retry_failed", logging.WARNING, error_code=exc.code.value)
            for used, _header, _owner in best.conflicts or []:
                if best.reports and get_leaf(best.data or {}, used):
                    rep = best.reports[used]
                    rep.warnings.append("label_mismatch")
                    if rep.status is FieldStatus.EXTRACTED:
                        rep.status = FieldStatus.EXTRACTED_WITH_WARNING
        if not best.schema_ok or best.data is None or best.reports is None:
            raise ServiceError(ErrorCode.PROVIDER_BAD_RESPONSE, "model output did not match the schema")

        mode = best.response.mode if best.response else "mock"
        reports = best.reports
        report = ValidationReport(
            schema_valid=True,
            total_fields=len(reports),
            filled_fields=sum(1 for p in reports if get_leaf(best.data, p)),
            empty_fields=sum(1 for p in reports if not get_leaf(best.data, p)),
            fields_with_warnings=sum(
                1 for r in reports.values() if r.warnings and r.status is not FieldStatus.REJECTED_UNSUPPORTED
            ),
            rejected_values=sum(1 for r in reports.values() if r.status is FieldStatus.REJECTED_UNSUPPORTED),
            fields=list(reports.values()),
            warnings=list(layout.warnings),
            ocr={
                "source": layout.source,
                "pages": len(layout.pages),
                "pages_sent_to_llm": doc.pages_included,
                "words": layout.word_count,
                "value_references": len(refmap),
                "low_confidence_words": sum(
                    1
                    for p in layout.pages
                    for ln in p.lines
                    for w in ln.words
                    if w.confidence is not None and w.confidence < 0.8
                ),
                "selected_checkboxes": sum(1 for c in doc.checkboxes if c["selected"]),
            },
            model_route={
                "attempts": [
                    {
                        "model_alias": a.response.model_alias,
                        "route_reason": a.response.route_reason,
                        "schema_ok": a.schema_ok,
                        "input_tokens": a.response.usage.input_tokens,
                        "output_tokens": a.response.usage.output_tokens,
                        "cost_status": a.response.usage.cost_status,
                        # field paths + reason codes only (never values): explains why an attempt was escalated
                        "rejected_fields": [
                            f"{p}:{','.join(r.warnings)}"
                            for p, r in (a.reports or {}).items()
                            if r.status is FieldStatus.REJECTED_UNSUPPORTED
                        ],
                    }
                    for a in attempts
                    if a.response
                ],
                # only when a second model call was really made: a rejected value alone (e.g. on the GPT-4o route,
                # which has no upward escalation) is visible in rejected_fields, not reported as an escalation
                "escalation_reason": reason if len(attempts) > 1 else None,
                "selected_attempt": attempts.index(best),
                "prompt_version": PROMPT_VERSION,
            },
        )
        if not layout.word_count:
            report.warnings.append("no_text_detected")
        self.metrics.record(
            "extraction",
            pages=len(layout.pages),
            ocr_lines=sum(len(p.lines) for p in layout.pages),
            ocr_warnings=len(layout.warnings) + report.ocr["low_confidence_words"],
            fields_filled=report.filled_fields,
            fields_warned=report.fields_with_warnings,
            fields_rejected=report.rejected_values,
            escalated=len(attempts) > 1,
            mode=mode,
        )
        return best.data, report, mode
