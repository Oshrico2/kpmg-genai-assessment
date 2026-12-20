"""Evidence-checked restoration and deterministic validation of the extracted form.

The model only proposes *which references* belong to which field. Here we (1) reject anything not traceable to this
request's OCR references or a selected checkbox label, (2) restore original values locally, and (3) check formats.
A present-but-invalid value is kept verbatim with a warning; untraceable values become "".
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from shared.contracts.extraction import FieldReport, FieldStatus, empty_form, get_leaf, leaf_paths, set_leaf
from shared.forms.form283 import CHECKBOX_FIELDS, DATE_FIELDS, label_words
from shared.privacy.israeli_id import is_valid_israeli_id
from shared.privacy.refs import TOKEN_RE, RefMap, UnknownRefError

SEPARATORS = re.compile(r"^[\s/.:\-,()'\"׳״]*$")


WORD = re.compile(r"[^\s/.:\-,()'\"׳״]+")


def restore_with_evidence(
    proposed: dict[str, Any],
    refmap: RefMap,
    checkboxes: list[dict],
    ref_conf: dict[str, float | None],
    segment_words: dict[str, set[str]] | None = None,
) -> tuple[dict[str, Any], dict[str, FieldReport]]:
    """``segment_words`` maps each OCR reference to the visible (printed) words of its own segment. Literal words
    are accepted inside a value only if they visibly occur next to that value's references; literal text before the
    first or after the last reference (typically copied label text) is trimmed with a warning."""
    segment_words = segment_words or {}
    result = empty_form()
    reports: dict[str, FieldReport] = {}
    selected_labels = {c["label"] for c in checkboxes if c.get("selected") and c.get("label")}
    for path in leaf_paths():
        raw = get_leaf(proposed, path)
        raw = raw.strip() if isinstance(raw, str) else ""
        if not raw:
            reports[path] = FieldReport(path=path, status=FieldStatus.EMPTY_NO_EVIDENCE)
            continue
        checkbox_field = next((f for f in CHECKBOX_FIELDS if f == path), None)
        if checkbox_field:
            if raw in CHECKBOX_FIELDS[checkbox_field] and raw in selected_labels:
                set_leaf(result, path, raw)
                reports[path] = FieldReport(
                    path=path, status=FieldStatus.EXTRACTED, evidence_refs=["checkbox"]
                )
            else:
                reports[path] = FieldReport(
                    path=path,
                    status=FieldStatus.REJECTED_UNSUPPORTED,
                    warnings=["not_a_selected_checkbox_option"],
                )
            continue
        matches = list(TOKEN_RE.finditer(raw))
        if not matches:
            reports[path] = FieldReport(
                path=path,
                status=FieldStatus.REJECTED_UNSUPPORTED,
                warnings=["value_not_traceable_to_ocr_evidence"],
            )
            continue
        notes: list[str] = []
        start, end = _extend_over_visible_text(raw, matches, segment_words)
        if WORD.search(raw[:start] + " " + raw[end:]):
            notes.append("trimmed_adjacent_label_text")
        core = raw[start:end]
        try:
            found = refmap.tokens_in(core)
            value = refmap.restore(core)
        except UnknownRefError:
            reports[path] = FieldReport(
                path=path, status=FieldStatus.REJECTED_UNSUPPORTED, warnings=["unknown_reference"]
            )
            continue
        if not all(refmap.get(t).provenance.startswith("ocr:") for t in found):
            reports[path] = FieldReport(
                path=path, status=FieldStatus.REJECTED_UNSUPPORTED, warnings=["reference_not_from_document"]
            )
            continue
        inner_words = WORD.findall(TOKEN_RE.sub(" ", core))
        allowed = set().union(*(segment_words.get(t, set()) for t in found)) if found else set()
        if any(w not in allowed for w in inner_words):
            reports[path] = FieldReport(
                path=path,
                status=FieldStatus.REJECTED_UNSUPPORTED,
                warnings=["value_not_traceable_to_ocr_evidence"],
            )
            continue
        value = re.sub(r"\s+", " ", value).strip()
        confs = [ref_conf.get(t) for t in found if ref_conf.get(t) is not None]
        set_leaf(result, path, value)
        reports[path] = FieldReport(
            path=path,
            status=FieldStatus.EXTRACTED_WITH_WARNING if notes else FieldStatus.EXTRACTED,
            evidence_refs=found,
            min_ocr_confidence=min(confs) if confs else None,
            warnings=notes,
        )
    _format_checks(result, reports)
    return result, reports


def _extend_over_visible_text(
    raw: str, matches: list[re.Match[str]], segment_words: dict[str, set[str]]
) -> tuple[int, int]:
    """Span of the value inside ``raw``: from the first to the last reference, extended over directly adjacent
    literal words that are visibly part of the same OCR segment and are not printed form labels - e.g. the initial in
    "D. [[W3_x]]" (single letters stay visible in the masked document). Copied label text is still trimmed."""
    labels = label_words()
    start, end = matches[0].start(), matches[-1].end()
    first_seg = segment_words.get(matches[0].group(0), set())
    last_seg = segment_words.get(matches[-1].group(0), set())
    for m in reversed(list(WORD.finditer(raw[:start]))):
        if m.group(0) in first_seg and m.group(0) not in labels:
            start = m.start()
        else:
            break
    offset = end
    for m in WORD.finditer(raw[offset:]):
        if m.group(0) in last_seg and m.group(0) not in labels:
            end = offset + m.end()
        else:
            break
    # keep the punctuation that closes a trailing literal ("... J.") but nothing beyond it
    while end < len(raw) and end > matches[-1].end() and raw[end] in ".'\"׳״":
        end += 1
    return start, end


def _restore_leading_zero(
    result: dict[str, Any], reports: dict[str, FieldReport], path: str, full: str
) -> None:
    """Israeli phone numbers start with 0. The form pre-prints a mark in the first digit box and OCR regularly
    returns that first digit as another digit ("6502474947" for 050-2474947). When the number has its complete
    length and becomes a well-formed number once the first digit is 0, the 0 is restored and the field is flagged
    (``leading_zero_restored``) so the correction is visible in the validation report. Any other shape - too short,
    too long, country code - is left exactly as read and only gets the format warning."""
    value = result[path]
    digits = _digits(value)
    if not digits or digits[0] == "0" or not re.fullmatch(full, "0" + digits[1:]):
        return
    first = next(i for i, c in enumerate(value) if c.isdigit())
    result[path] = value[:first] + "0" + value[first + 1 :]
    _warn(reports, path, "leading_zero_restored")


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _warn(reports: dict[str, FieldReport], path: str, code: str) -> None:
    rep = reports[path]
    rep.warnings.append(code)
    if rep.status is FieldStatus.EXTRACTED:
        rep.status = FieldStatus.EXTRACTED_WITH_WARNING


def _date(result: dict[str, Any], field: str) -> dt.date | None:
    d = result[field]
    if not any(d.values()):
        return None
    try:
        return dt.date(int(d["year"]), int(d["month"]), int(d["day"]))
    except (ValueError, TypeError):
        return None


def _format_checks(result: dict[str, Any], reports: dict[str, FieldReport]) -> None:
    idn = result["idNumber"]
    if idn:
        if not idn.isdigit():
            _warn(reports, "idNumber", "id_not_digits")
        elif len(idn) != 9:
            _warn(reports, "idNumber", "id_not_9_digits")
        elif not is_valid_israeli_id(idn):
            _warn(reports, "idNumber", "id_checksum_failed")

    for field in DATE_FIELDS:
        parts = result[field]
        filled = [k for k in ("day", "month", "year") if parts[k]]
        if not filled:
            continue
        if len(filled) < 3:
            for k in filled:
                _warn(reports, f"{field}.{k}", "partial_date")
            continue
        if (
            not (
                re.fullmatch(r"\d{1,2}", parts["day"])
                and re.fullmatch(r"\d{1,2}", parts["month"])
                and re.fullmatch(r"\d{4}", parts["year"])
            )
            or _date(result, field) is None
        ):
            for k in ("day", "month", "year"):
                _warn(reports, f"{field}.{k}", "invalid_date")
        elif not 1900 <= int(parts["year"]) <= 2100:
            _warn(reports, f"{field}.year", "implausible_year")

    birth, injury, filled_on = (_date(result, f) for f in ("dateOfBirth", "dateOfInjury", "formFillingDate"))
    if birth and injury and injury < birth:
        _warn(reports, "dateOfInjury.year", "injury_before_birth")
    if injury and filled_on and filled_on < injury:
        _warn(reports, "formFillingDate.year", "form_filled_before_injury")

    _restore_leading_zero(result, reports, "mobilePhone", r"05\d{8}")
    _restore_leading_zero(result, reports, "landlinePhone", r"0\d{8,9}")
    mob = result["mobilePhone"]
    if mob and not re.fullmatch(r"05\d{8}", _digits(mob)):
        _warn(reports, "mobilePhone", "mobile_format_unexpected")
    land = result["landlinePhone"]
    if land and not re.fullmatch(r"0\d{8,9}", _digits(land)):
        _warn(reports, "landlinePhone", "landline_format_unexpected")
    pc = result["address"]["postalCode"]
    if pc and not re.fullmatch(r"\d{5}|\d{7}", pc):
        _warn(reports, "address.postalCode", "postal_code_not_5_or_7_digits")
    t = result["timeOfInjury"]
    if t and not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", t):
        _warn(reports, "timeOfInjury", "time_format_unexpected")
    for path in ("address.houseNumber", "address.apartment", "address.entrance"):
        v = get_leaf(result, path)
        if v and len(v) > 6:
            _warn(reports, path, "unexpected_length")
