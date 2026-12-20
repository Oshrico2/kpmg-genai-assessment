import io

import pytest
from PIL import Image

from evals.runners.metrics import aggregate, compare
from services.extraction.app.document import build_safe_document
from services.extraction.app.ocr.layout import Box, Layout, Line, Page, SelectionMark, Word
from services.extraction.app.ocr.text_layer import pdf_text_layout
from services.extraction.app.upload import sniff_and_validate
from services.extraction.app.validation import restore_with_evidence
from shared.contracts.errors import ServiceError
from shared.contracts.extraction import FieldStatus, empty_form
from shared.privacy.refs import RefKind, RefMap
from tests.conftest import REAL_FORMS, ROOT

FORMS = ROOT / "evals" / "fixtures" / "forms"
MB = 1024 * 1024


def W(text, x0, y0, x1=None, y1=None, c=0.99):
    return Word(
        text, Box(x0, y0, x1 if x1 is not None else x0 + 8 * len(text), y1 if y1 is not None else y0 + 10), c
    )


def test_upload_sniffing_ignores_extension_and_rejects_bad_files():
    pdf = (FORMS / "syn_he_full.pdf").read_bytes()
    assert sniff_and_validate(pdf, max_bytes=10 * MB, max_pages=4) == ("pdf", 1)
    assert (
        sniff_and_validate((FORMS / "syn_he_full.jpg").read_bytes(), max_bytes=10 * MB, max_pages=4)[0]
        == "jpg"
    )
    png = io.BytesIO()
    Image.new("RGB", (10, 10)).save(png, "PNG")
    for data, code in [
        (b"", "CORRUPT_FILE"),
        (b"%PDF-1.7 garbage", "CORRUPT_FILE"),
        (png.getvalue(), "UNSUPPORTED_MEDIA_TYPE"),
        (b"\xff\xd8\xff\xe0broken", "CORRUPT_FILE"),
        (pdf, "PAYLOAD_TOO_LARGE"),
    ]:
        with pytest.raises(ServiceError) as e:
            sniff_and_validate(data, max_bytes=1000 if data is pdf else 10 * MB, max_pages=4)
        assert e.value.code.value == code


def test_too_many_pages():
    with pytest.raises(ServiceError) as e:
        sniff_and_validate((FORMS / "syn_he_full.pdf").read_bytes(), max_bytes=10 * MB, max_pages=0)
    assert e.value.code.value == "TOO_MANY_PAGES"


def test_safe_document_masks_values_keeps_labels_and_groups_digit_boxes():
    words = [W("שם", 850, 100), W("משפחה", 800, 100), W("כהנוביץ", 820, 130)]
    words += [W(d, 100 + i * 14, 130, 108 + i * 14) for i, d in enumerate("01011990")]
    layout = Layout(
        pages=[
            Page(
                1,
                lines=[Line(words[:2]), Line(words[2:])],
                marks=[SelectionMark(True, Box(900, 300, 910, 310))],
            )
        ],
        source="test",
    )
    layout.pages[0].lines.append(Line([W("זכר", 860, 300, 895, 310)]))
    m = RefMap()
    doc = build_safe_document(layout, m)
    msg = doc.to_message()
    assert "שם משפחה" in msg and "כהנוביץ" not in msg and "1990" not in msg
    date_seg = next(s for s in doc.segments if "/" in s.text)
    assert [m.get(t).original for t in date_seg.refs] == ["01", "01", "1990"]
    assert doc.checkboxes[0]["label"] == "זכר" and doc.checkboxes[0]["selected"] is True
    assert all(m.get(t).provenance.startswith("ocr:") for t in date_seg.refs)


def test_ocr_refs_are_per_occurrence():
    m = RefMap()
    a = m.add("1", RefKind.DIGITS, "ocr:p1s1", dedupe=False)
    b = m.add("1", RefKind.DIGITS, "ocr:p1s2", dedupe=False)
    assert a != b


def _proposal(**kw):
    p = empty_form()
    p.update(kw)
    return p


def test_restore_rejects_untraceable_values_and_validates_formats():
    m = RefMap()
    name = m.add("כהן", RefKind.WORD, "ocr:p1s1", dedupe=False)
    idt = m.add("123456789", RefKind.DIGITS, "ocr:p1s2", dedupe=False)
    d, mo, y = (m.add(v, RefKind.DIGITS, "ocr:p1s3", dedupe=False) for v in ("31", "02", "1990"))
    h, mi = (m.add(v, RefKind.DIGITS, "ocr:p1s4", dedupe=False) for v in ("25", "61"))
    user_tok = m.add("x", RefKind.WORD, "user:cur")
    prop = _proposal(
        lastName=name,
        firstName="Moshe",
        idNumber=idt,
        gender="נקבה",
        jobType=user_tok,
        timeOfInjury=f"{h}:{mi}",
        accidentLocation="במפעל",
        dateOfBirth={"day": d, "month": mo, "year": y},
    )
    boxes = [{"label": "במפעל", "selected": True}, {"label": "נקבה", "selected": False}]
    data, rep = restore_with_evidence(prop, m, boxes, {})
    assert data["lastName"] == "כהן" and rep["lastName"].status is FieldStatus.EXTRACTED
    assert (
        data["firstName"] == "" and rep["firstName"].status is FieldStatus.REJECTED_UNSUPPORTED
    )  # invented text
    assert (
        data["gender"] == "" and rep["gender"].status is FieldStatus.REJECTED_UNSUPPORTED
    )  # unselected checkbox
    assert data["jobType"] == "" and "reference_not_from_document" in rep["jobType"].warnings
    assert data["accidentLocation"] == "במפעל"
    assert (
        data["idNumber"] == "123456789" and "id_checksum_failed" in rep["idNumber"].warnings
    )  # faithful + warning
    assert "invalid_date" in rep["dateOfBirth.day"].warnings
    assert data["timeOfInjury"] == "25:61" and "time_format_unexpected" in rep["timeOfInjury"].warnings


def test_restore_rejects_foreign_tokens():
    other = RefMap().add("1", RefKind.DIGITS, "ocr:p1s1")
    data, rep = restore_with_evidence(_proposal(idNumber=other), RefMap(), [], {})
    assert data["idNumber"] == "" and rep["idNumber"].warnings == ["unknown_reference"]


def test_metrics_denominators_do_not_reward_blank_fields():
    exp = _proposal(lastName="a", firstName="b")
    pred = _proposal(lastName="a", firstName="", idNumber="999")
    agg = aggregate([compare(exp, pred)])
    assert agg["exact_match_on_answerable"] == 0.5  # 1 of 2 answerable
    assert agg["counts"]["false_fill"] == 1 and agg["false_fill_rate"] == round(1 / 33, 4)
    assert agg["precision_nonempty"] == 0.5


def test_synthetic_pdf_text_layer_reads_hebrew_logically_and_ticks():
    layout = pdf_text_layout((FORMS / "syn_he_full.pdf").read_bytes())
    text = " ".join(w.text for p in layout.pages for ln in p.lines for w in ln.words)
    assert "ברקוביץ" in text and "שם משפחה" in text
    assert sum(m.selected for m in layout.pages[0].marks) == 3  # gender, location, health fund


@pytest.mark.realdata
@pytest.mark.skipif(not (REAL_FORMS / "283_raw.pdf").exists(), reason="KPMG PDFs not present locally")
def test_blank_supplied_form_produces_no_value_references():
    m = RefMap()
    doc = build_safe_document(pdf_text_layout((REAL_FORMS / "283_raw.pdf").read_bytes()), m)
    assert len(m) == 0 and not any(c["selected"] for c in doc.checkboxes)


def test_literal_words_allowed_only_when_visible_in_the_values_own_segment():
    m = RefMap()
    a, b = (
        m.add("נתקלתי", RefKind.WORD, "ocr:p1s9", dedupe=False),
        m.add("הברך", RefKind.WORD, "ocr:p1s9", dedupe=False),
    )
    job = m.add("גננת", RefKind.WORD, "ocr:p1s7", dedupe=False)
    seg_words = {a: {"על"}, b: {"על"}, job: {"כאשר", "עבדתי", "ב"}}
    prop = _proposal(
        accidentDescription=f"{a} על {b}", jobType=f"כאשר עבדתי ב {job}", injuredBodyPart=f"{a} invented {b}"
    )
    data, rep = restore_with_evidence(prop, m, [], {}, seg_words)
    assert data["accidentDescription"] == "נתקלתי על הברך"  # visible connector word kept
    assert data["jobType"] == "גננת" and "trimmed_adjacent_label_text" in rep["jobType"].warnings
    assert data["injuredBodyPart"] == "" and rep["injuredBodyPart"].status is FieldStatus.REJECTED_UNSUPPORTED


def test_near_labels_follow_rtl_field_boxes():
    # labels row: "דירה" (x 430-465) and "יישוב" (x 267-301); value "12" under דירה extends left of the label
    words = [W("דירה", 430, 400, 465, 412), W("יישוב", 267, 400, 301, 412), W("מיקוד", 101, 400, 139, 412)]
    vals = [W("12", 408, 422, 432, 434), W("4951234", 77, 422, 146, 434)]
    layout = Layout(pages=[Page(1, lines=[Line(words), Line(vals)])], source="test")
    doc = build_safe_document(layout, RefMap())
    near = {s.text and s.refs[0]: s.near for s in doc.segments if s.refs}
    above = sorted(v["above"] for v in near.values())
    assert above == ["דירה", "מיקוד"]


def test_centered_date_boxes_get_the_label_they_overlap():
    # two date labels on one printed row; the left date box extends past its label's right edge
    labels = [W("תאריך", 128, 76, 271, 89), W("קבלת", 393, 80, 542, 93)]
    left = [W(d, 101 + i * 25, 107, 109 + i * 25, 119) for i, d in enumerate("25012023")]
    right = [W(d, 337 + i * 25, 110, 345 + i * 25, 122) for i, d in enumerate("02021999")]
    layout = Layout(
        pages=[Page(1, lines=[Line(labels[:1]), Line(labels[1:]), Line(left), Line(right)])], source="t"
    )
    m = RefMap()
    doc = build_safe_document(layout, m)
    by_first = {
        m.get(s.refs[0]).original + m.get(s.refs[2]).original: s.near.get("above")
        for s in doc.segments
        if len(s.refs) == 3
    }
    assert by_first == {"252023": "תאריך", "021999": "קבלת"}


# ---- submission round: OCR artefacts found on the supplied sample forms (generic rules, synthetic values) ----
def test_printed_label_glued_to_a_mark_is_not_a_value():
    # DI returns the signature label and the printed X as one word ("חתימהX"); it must stay template text
    words = [W("חתימהX", 296, 826, 362, 842, c=0.82), W("שם", 880, 830), W("המבקש", 820, 830)]
    doc = build_safe_document(Layout(pages=[Page(1, lines=[Line(words)])], source="t"), RefMap())
    assert all(s.kind == "label" and not s.refs for s in doc.segments)


def test_row_label_inside_a_mixed_segment_is_evidence_for_the_value_to_its_left():
    # OCR merged the time and the printed "כאשר עבדתי ב" into one run; the job is the value left of that label
    row = [W("09:45", 520, 545, 566, 558), W("כאשר", 480, 546, 512, 558), W("עבדתי", 440, 546, 474, 558)]
    row += [W("ב", 419, 546, 428, 558)]
    job = [W("נגרות", 320, 545, 375, 558)]
    other = [W("בשעה", 638, 548, 680, 559)]
    layout = Layout(pages=[Page(1, lines=[Line(row), Line(job), Line(other)])], source="t")
    m = RefMap()
    doc = build_safe_document(layout, m)
    seg = next(s for s in doc.segments if s.refs and m.get(s.refs[0]).original == "נגרות")
    assert seg.near["right"] == "כאשר עבדתי ב"


def test_stray_single_character_is_not_label_evidence():
    words = [W("טלפון", 450, 449, 485, 461), W("נייד", 422, 449, 446, 461)]
    layout = Layout(
        pages=[
            Page(
                1,
                lines=[
                    Line(words),
                    Line([W("ח", 586, 468, 600, 478, c=0.18)]),
                    Line([W("0541112233", 159, 466, 406, 480)]),
                ],
            )
        ],
        source="t",
    )
    doc = build_safe_document(layout, RefMap())
    near = next(s.near for s in doc.segments if s.refs)
    assert near.get("above") == "טלפון נייד" and "right" not in near


def test_words_of_one_value_returned_as_separate_ocr_lines_keep_reading_order():
    # digitally filled PDF: each word is its own OCR line; English inside the RTL form reads left to right
    lines = [Line([W("Haifa", 226, 638, 267, 649)]), Line([W("12", 188, 638, 209, 649)])]
    lines += [Line([W("Hanamal", 100, 638, 170, 649)])]
    m = RefMap()
    doc = build_safe_document(Layout(pages=[Page(1, lines=lines)], source="t"), m)
    assert [m.restore(s.text) for s in doc.segments] == ["Hanamal 12 Haifa"]


def test_neighbouring_cells_under_different_headers_are_never_joined():
    labels = [Line([W("יישוב", 267, 407, 301, 418)]), Line([W("מיקוד", 101, 407, 139, 419)])]
    values = [Line([W("רעננה", 171, 427, 250, 440)]), Line([W("4951234", 77, 427, 152, 440)])]
    m = RefMap()
    doc = build_safe_document(Layout(pages=[Page(1, lines=labels + values)], source="t"), m)
    assert sorted(m.restore(s.text) for s in doc.segments if s.refs) == ["4951234", "רעננה"]


@pytest.mark.parametrize(
    "field,read,expected,warning",
    [
        ("mobilePhone", "6541112233", "0541112233", "leading_zero_restored"),  # pre-printed mark read as 6
        ("mobilePhone", "8541112233", "0541112233", "leading_zero_restored"),
        ("landlinePhone", "836001122", "036001122", "leading_zero_restored"),
        ("mobilePhone", "0541112233", "0541112233", None),  # already well-formed: untouched
        ("mobilePhone", "541112233", "541112233", "mobile_format_unexpected"),  # incomplete: never guessed
        (
            "mobilePhone",
            "6741112233",
            "6741112233",
            "mobile_format_unexpected",
        ),  # would not be a mobile number
        (
            "landlinePhone",
            "97236001122",
            "97236001122",
            "landline_format_unexpected",
        ),  # country code: as read
    ],
)
def test_phone_leading_zero_is_restored_only_for_complete_well_formed_numbers(field, read, expected, warning):
    m = RefMap()
    tok = m.add(read, RefKind.DIGITS, "ocr:p1s1", dedupe=False)
    data, rep = restore_with_evidence(_proposal(**{field: tok}), m, [], {})
    assert data[field] == expected
    assert rep[field].warnings == ([warning] if warning else [])
    assert rep[field].status is (FieldStatus.EXTRACTED_WITH_WARNING if warning else FieldStatus.EXTRACTED)


def test_visible_initial_next_to_the_references_is_kept_but_label_text_is_trimmed():
    m = RefMap()
    sig = m.add("Abramson", RefKind.WORD, "ocr:p1s5", dedupe=False)
    job = m.add("גננת", RefKind.WORD, "ocr:p1s7", dedupe=False)
    seg_words = {sig: {"D"}, job: {"כאשר", "עבדתי", "ב"}}
    prop = _proposal(signature=f"D. {sig}", jobType=f"כאשר עבדתי ב {job}", lastName=f"X. {sig}")
    data, rep = restore_with_evidence(prop, m, [], {}, seg_words)
    assert data["signature"] == "D. Abramson" and rep["signature"].warnings == []
    assert data["jobType"] == "גננת" and "trimmed_adjacent_label_text" in rep["jobType"].warnings
    assert data["lastName"] == "Abramson"  # an initial that is not visible in the segment is not accepted


# ---- column-header consistency check (live finding: an apartment number under "דירה" returned as the entrance) ----
def _address_row_layout() -> Layout:
    headers = [W("כניסה", 510, 407, 550, 418), W("דירה", 431, 407, 465, 418), W("יישוב", 266, 407, 301, 418)]
    values = [W("7", 408, 424, 422, 439), W("רעננה", 169, 427, 257, 440)]
    lines = [Line([h]) for h in headers] + [Line([v]) for v in values]
    return Layout(pages=[Page(1, lines=lines)], source="t")


class _StubGateway:
    """First answer swaps apartment/entrance; after the code note the mapping follows the column headers."""

    def __init__(self, fix_on_note: bool):
        self.fix_on_note = fix_on_note
        self.requests = []

    async def chat(self, req):
        import json as _json
        import re as _re

        from shared.contracts.gateway import AttemptInfo, GatewayChatResponse, Usage

        self.requests.append(req)
        doc = _json.loads(req.messages[1].content.split(":", 1)[1])
        by_header = {
            s["near_labels"]["above"]: s["text"] for s in doc["pages"][0]["segments"] if "near_labels" in s
        }
        noted = any(m.role == "system" and "CHECK (code)" in (m.content or "") for m in req.messages[2:])
        form = empty_form()
        form["address"]["city"] = by_header["יישוב"]
        form["address"]["apartment" if (noted and self.fix_on_note) else "entrance"] = by_header["דירה"]
        assert _re.fullmatch(r"\[\[D\d+_\w{4}\]\]", by_header["דירה"])  # the model only ever sees references
        return GatewayChatResponse(
            content=_json.dumps(form),
            model_alias="full",
            route_reason="extract:complex",
            mode="mock",
            attempts=[AttemptInfo(model_alias="full", status="ok", latency_ms=1)],
            usage=Usage(input_tokens=1, output_tokens=1, cost_status="mock"),
        )


class _NoMetrics:
    def record(self, *a, **k):
        pass


@pytest.mark.parametrize("fix_on_note", [True, False])
async def test_value_under_another_fields_column_header_gets_one_corrective_round(fix_on_note):
    from services.extraction.app.extractor import Extractor

    gw = _StubGateway(fix_on_note)
    data, report, _ = await Extractor(gw, _NoMetrics()).extract(_address_row_layout())
    assert len(gw.requests) == 2  # exactly one corrective round
    note = gw.requests[1].messages[-1].content
    assert "address.entrance" in note and "דירה" in note and "address.apartment" in note
    assert "7" not in note and "רעננה" not in note  # the note is value-free
    assert report.model_route["escalation_reason"] == "label_conflict"
    by_path = {f.path: f for f in report.fields}
    if fix_on_note:
        assert (data["address"]["apartment"], data["address"]["entrance"]) == ("7", "")
        assert report.model_route["selected_attempt"] == 1 and not by_path["address.apartment"].warnings
    else:  # a model that ignores the note: the value is kept as read but flagged for the reviewer
        assert data["address"]["entrance"] == "7"
        assert "label_mismatch" in by_path["address.entrance"].warnings
        assert by_path["address.entrance"].status is FieldStatus.EXTRACTED_WITH_WARNING


async def test_consistent_mapping_needs_no_second_call():
    from services.extraction.app.extractor import Extractor, label_conflicts

    class Good(_StubGateway):
        async def chat(self, req):
            req.messages.append(req.messages[0].model_copy(update={"content": "CHECK (code) pretend"}))
            return await super().chat(req)

    gw = Good(fix_on_note=True)
    data, report, _ = await Extractor(gw, _NoMetrics()).extract(_address_row_layout())
    assert len(gw.requests) == 1 and report.model_route["escalation_reason"] is None
    assert data["address"]["apartment"] == "7" and label_conflicts is not None


# ---- one printed value fills one table cell (manual live finding: apartment number also returned as entrance) ----
class _MappingGateway(_StubGateway):
    """Returns the form produced by ``mapping(by_header)`` - by_header maps a column header to its reference."""

    def __init__(self, mapping):
        super().__init__(fix_on_note=False)
        self.mapping = mapping

    async def chat(self, req):
        import json as _json

        from shared.contracts.gateway import AttemptInfo, GatewayChatResponse, Usage

        self.requests.append(req)
        doc = _json.loads(req.messages[1].content.split(":", 1)[1])
        by_header = {}
        for s in doc["pages"][0]["segments"]:
            if "near_labels" in s:
                by_header.setdefault(s["near_labels"]["above"], s["text"])
        form = empty_form()
        self.mapping(form, by_header)
        return GatewayChatResponse(
            content=_json.dumps(form),
            model_alias="full",
            route_reason="extract:complex",
            mode="mock",
            attempts=[AttemptInfo(model_alias="full", status="ok", latency_ms=1)],
            usage=Usage(input_tokens=1, output_tokens=1, cost_status="mock"),
        )


async def test_reference_duplicated_into_a_second_table_field_is_removed_without_a_second_call():
    from services.extraction.app.extractor import Extractor

    def duplicate(form, h):
        form["address"]["apartment"] = h["דירה"]
        form["address"]["entrance"] = h["דירה"]  # the same printed occurrence, returned twice
        form["address"]["city"] = h["יישוב"]

    gw = _MappingGateway(duplicate)
    data, report, _ = await Extractor(gw, _NoMetrics()).extract(_address_row_layout())
    assert (data["address"]["apartment"], data["address"]["entrance"], data["address"]["city"]) == (
        "7",
        "",
        "רעננה",
    )
    assert len(gw.requests) == 1  # decided by geometry, no corrective model call
    by_path = {f.path: f for f in report.fields}
    assert by_path["address.entrance"].warnings == ["duplicate_of_other_column"]
    assert by_path["address.entrance"].status is FieldStatus.REJECTED_UNSUPPORTED
    assert (
        by_path["address.apartment"].status is FieldStatus.EXTRACTED
        and not by_path["address.apartment"].warnings
    )


def _two_equal_cells_layout() -> Layout:
    """Entrance and apartment really contain the same text: two printed occurrences, two references."""
    headers = [W("כניסה", 510, 407, 550, 418), W("דירה", 431, 407, 465, 418), W("יישוב", 266, 407, 301, 418)]
    values = [W("7", 523, 424, 537, 439), W("7", 408, 424, 422, 439), W("רעננה", 169, 427, 257, 440)]
    return Layout(pages=[Page(1, lines=[Line([w]) for w in headers + values])], source="t")


async def test_two_cells_with_the_same_text_are_both_kept():
    from services.extraction.app.extractor import Extractor

    def both(form, h):
        assert h["כניסה"] != h["דירה"]  # each OCR occurrence has its own reference
        form["address"]["entrance"], form["address"]["apartment"] = h["כניסה"], h["דירה"]

    gw = _MappingGateway(both)
    data, report, _ = await Extractor(gw, _NoMetrics()).extract(_two_equal_cells_layout())
    assert (data["address"]["entrance"], data["address"]["apartment"]) == ("7", "7")
    assert len(gw.requests) == 1 and all(not f.warnings for f in report.fields)


def test_duplicate_rule_only_removes_what_the_header_owner_already_holds():
    from services.extraction.app.document import build_safe_document
    from services.extraction.app.extractor import drop_duplicated_references
    from shared.privacy.refs import RefMap

    doc = build_safe_document(_address_row_layout(), RefMap())
    ref = {s.near.get("above"): s.text for s in doc.segments if s.near.get("above")}
    apt, city = ref["דירה"], ref["יישוב"]

    def run(**address):
        form = empty_form()
        form["address"].update(address)
        return drop_duplicated_references(doc, form), form["address"]

    # misplaced but NOT duplicated: nothing is removed (the corrective round / warning handles it)
    assert run(entrance=apt) == ([], {**empty_form()["address"], "entrance": apt})
    # the header's own field holds a different reference: nothing is removed
    changed, address = run(entrance=apt, apartment=city)
    assert changed == [] and address["entrance"] == apt
    # duplicated: removed from the field that is not under its header, other content of that field is kept
    changed, address = run(entrance=f"{city} {apt}", apartment=apt)
    assert changed == ["address.entrance"] and address["entrance"] == city and address["apartment"] == apt
    # fields outside the single-cell table are never touched
    form = empty_form()
    form["address"]["apartment"], form["accidentDescription"] = apt, apt
    assert drop_duplicated_references(doc, form) == [] and form["accidentDescription"] == apt


async def test_rejected_value_without_a_second_call_is_not_reported_as_an_escalation():
    """The GPT-4o route has no upward escalation: a value refused by the duplicate rule is listed under
    rejected_fields, and ``escalation_reason`` stays empty because only one model call was made."""
    from services.extraction.app.extractor import Extractor

    def duplicate(form, h):
        form["address"]["apartment"] = form["address"]["entrance"] = h["דירה"]

    gw = _MappingGateway(duplicate)
    _, report, _ = await Extractor(gw, _NoMetrics()).extract(_address_row_layout())
    route = report.model_route
    assert len(gw.requests) == 1 and route["escalation_reason"] is None
    assert route["attempts"][0]["rejected_fields"] == ["address.entrance:duplicate_of_other_column"]
