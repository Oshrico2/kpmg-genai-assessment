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
