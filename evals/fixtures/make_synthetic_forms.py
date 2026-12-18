"""Generate SYNTHETIC form-283-style documents (own simplified layout, fake identities) + ground truth.

    python -m evals.fixtures.make_synthetic_forms

Outputs (committed, contain no real data): evals/fixtures/forms/<id>.pdf, <id>.jpg, evals/fixtures/ground_truth/<id>.json
and evals/fixtures/ocr_replay/<sha256-of-jpg>.json (offline OCR replay for the JPG variants; labeled mock:replay).
Hebrew is drawn in visual order (like the supplied PDFs) so the offline text-layer OCR reads it back logically.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pypdfium2 as pdfium
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from services.extraction.app.ocr.text_layer import layout_to_json, pdf_text_layout
from shared.contracts.extraction import empty_form, set_leaf
from shared.privacy.israeli_id import make_valid_israeli_id

HERE = Path(__file__).resolve().parent
FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
W, H = A4
SIZE = 10


def _font() -> str:
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            pdfmetrics.registerFont(TTFont("U", p))
            return "U"
    raise SystemExit("No Hebrew-capable TTF font found")


def is_he(s: str) -> bool:
    return any("֐" <= c <= "׿" for c in s)


def draw_rtl(c: canvas.Canvas, text: str, x_right: float, y: float, size: float = SIZE) -> None:
    """Draw words right-to-left; Hebrew words are written reversed (visual order) like the supplied PDFs."""
    x = x_right
    for word in text.split():
        shown = word[::-1] if is_he(word) else word
        w = pdfmetrics.stringWidth(shown, "U", size)
        c.setFont("U", size)
        c.drawString(x - w, y, shown)
        x -= w + pdfmetrics.stringWidth(" ", "U", size) * 1.6


def draw_ltr_words(c, words: list[str], x_left: float, y: float, size: float = SIZE) -> None:
    x = x_left
    for word in words:
        c.setFont("U", size)
        c.drawString(x, y, word)
        x += pdfmetrics.stringWidth(word, "U", size) + 12


def digit_boxes(c, digits: str, x_left: float, y: float, step: float = 13) -> None:
    c.setFont("U", SIZE)
    for i, d in enumerate(digits):
        c.drawString(x_left + i * step, y, d)


def checkbox(c, x: float, y: float, checked: bool) -> None:
    c.setFont("U", SIZE)
    c.drawString(x, y, "☐")
    if checked:
        p = c.beginPath()
        p.moveTo(x + 1, y + 4)
        p.curveTo(x + 3, y + 1, x + 4, y + 1, x + 9, y + 8)
        c.drawPath(p, stroke=1, fill=0)


def render(case: dict) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    v = case["values"]
    draw_rtl(c, "בקשה למתן טיפול רפואי לנפגע עבודה - עצמאי", W - 40, H - 50, 13)
    draw_rtl(c, "תאריך מילוי הטופס", 230, H - 80)
    draw_rtl(c, "תאריך קבלת הטופס בקופה", 470, H - 80)
    if v.get("formFillingDate"):
        digit_boxes(c, v["formFillingDate"], 120, H - 98)
    if v.get("formReceiptDateAtClinic"):
        digit_boxes(c, v["formReceiptDateAtClinic"], 350, H - 98)
    draw_rtl(c, "תאריך הפגיעה", W - 60, H - 140)
    if v.get("dateOfInjury"):
        digit_boxes(c, v["dateOfInjury"], W - 220, H - 158)
    draw_rtl(c, "שם משפחה", W - 40, H - 200)
    draw_rtl(c, "שם פרטי", W - 220, H - 200)
    draw_rtl(c, "ת.ז.", W - 380, H - 200)
    if v.get("lastName"):
        draw_rtl(c, v["lastName"], W - 45, H - 222)
    if v.get("firstName"):
        draw_rtl(c, v["firstName"], W - 225, H - 222)
    if v.get("idNumber"):
        digit_boxes(c, v["idNumber"], 60, H - 222)
    draw_rtl(c, "מין", W - 40, H - 260)
    draw_rtl(c, "זכר", W - 80, H - 278)
    checkbox(c, W - 75, H - 278, v.get("gender") == "זכר")
    draw_rtl(c, "נקבה", W - 140, H - 278)
    checkbox(c, W - 135, H - 278, v.get("gender") == "נקבה")
    draw_rtl(c, "תאריך לידה", W - 260, H - 260)
    if v.get("dateOfBirth"):
        digit_boxes(c, v["dateOfBirth"], W - 380, H - 278)
    cols = [
        ("רחוב / תא דואר", W - 40, "street"),
        ("מס' בית", W - 200, "houseNumber"),
        ("כניסה", W - 260, "entrance"),
        ("דירה", W - 320, "apartment"),
        ("יישוב", W - 380, "city"),
        ("מיקוד", W - 500, "postalCode"),
    ]
    for label, x, key in cols:
        draw_rtl(c, label, x, H - 320)
        if v.get(key):
            (
                draw_rtl(c, v[key], x - 3, H - 340)
                if is_he(v[key]) or not v[key].isdigit()
                else draw_ltr_words(c, [v[key]], x - 45, H - 340)
            )
    draw_rtl(c, "טלפון קווי", W - 40, H - 375)
    draw_rtl(c, "טלפון נייד", W - 300, H - 375)
    if v.get("landlinePhone"):
        digit_boxes(c, v["landlinePhone"], W - 200, H - 393)
    if v.get("mobilePhone"):
        digit_boxes(c, v["mobilePhone"], 60, H - 393)
    draw_rtl(c, "בתאריך", W - 40, H - 440)
    draw_rtl(c, "בשעה", W - 200, H - 440)
    if v.get("timeOfInjury"):
        draw_ltr_words(c, [v["timeOfInjury"]], W - 290, H - 440)
    draw_rtl(c, "כאשר עבדתי ב", W - 330, H - 440)
    if v.get("jobType"):
        draw_rtl(c, v["jobType"], 220, H - 440) if is_he(v["jobType"]) else draw_ltr_words(
            c, v["jobType"].split(), 60, H - 440
        )
    draw_rtl(c, "סוג העבודה", 200, H - 458)
    draw_rtl(c, "מקום התאונה:", W - 40, H - 490)
    for i, opt in enumerate(["במפעל", "אחר"]):
        x = W - 140 - i * 80
        draw_rtl(c, opt, x, H - 490)
        checkbox(c, x + 5, H - 490, v.get("accidentLocation") == opt)
    rows = [
        ("כתובת מקום התאונה", "accidentAddress", H - 525),
        ("נסיבות הפגיעה / תאור התאונה", "accidentDescription", H - 575),
        ("האיבר שנפגע", "injuredBodyPart", H - 625),
    ]
    for label, key, y in rows:
        draw_rtl(c, label, W - 40, y)
        if v.get(key):
            (
                draw_rtl(c, v[key], W - 60, y - 20)
                if is_he(v[key])
                else draw_ltr_words(c, v[key].split(), 60, y - 20)
            )
    draw_rtl(c, "חתימה", 260, H - 690)
    if v.get("signature"):
        draw_rtl(c, v["signature"], 200, H - 690) if is_he(v["signature"]) else draw_ltr_words(
            c, v["signature"].split(), 60, H - 690
        )
    draw_rtl(c, "הנפגע חבר בקופת חולים", W - 40, H - 740)
    for i, opt in enumerate(["כללית", "מאוחדת", "מכבי", "לאומית"]):
        x = W - 220 - i * 80
        draw_rtl(c, opt, x, H - 740)
        checkbox(c, x + 5, H - 740, v.get("healthFundMember") == opt)
    draw_rtl(c, "מסמך סינתטי לבדיקות בלבד", W - 40, 30, 8)
    draw_ltr_words(c, ["SYNTHETIC", "TEST", "DOCUMENT"], 40, 30, 8)
    c.showPage()
    c.save()
    return buf.getvalue()


def expected(values: dict) -> dict:
    out = empty_form()
    simple = [
        "lastName",
        "firstName",
        "idNumber",
        "gender",
        "landlinePhone",
        "mobilePhone",
        "jobType",
        "timeOfInjury",
        "accidentLocation",
        "accidentAddress",
        "accidentDescription",
        "injuredBodyPart",
        "signature",
    ]
    for k in simple:
        if values.get(k):
            out[k] = values[k]
    for k in ("street", "houseNumber", "entrance", "apartment", "city", "postalCode"):
        if values.get(k):
            out["address"][k] = values[k]
    for k in ("dateOfBirth", "dateOfInjury", "formFillingDate", "formReceiptDateAtClinic"):
        if values.get(k):
            s = values[k]
            set_leaf(out, f"{k}.day", s[:2])
            set_leaf(out, f"{k}.month", s[2:4])
            set_leaf(out, f"{k}.year", s[4:])
    if values.get("healthFundMember"):
        out["medicalInstitutionFields"]["healthFundMember"] = values["healthFundMember"]
    return out


CASES = [
    {
        "id": "syn_he_full",
        "language": "he",
        "values": {
            "lastName": "ברקוביץ",
            "firstName": "נועה",
            "idNumber": make_valid_israeli_id("03456789"),
            "gender": "נקבה",
            "dateOfBirth": "07091988",
            "street": "הנרקיסים",
            "houseNumber": "4",
            "entrance": "2",
            "apartment": "9",
            "city": "רמת השרון",
            "postalCode": "4720123",
            "landlinePhone": "039876543",
            "mobilePhone": "0521234567",
            "jobType": "גננת",
            "dateOfInjury": "03032024",
            "timeOfInjury": "08:45",
            "accidentLocation": "במפעל",
            "accidentAddress": "הזית 3 רעננה",
            "accidentDescription": "נתקלתי במדרגה ונפלתי על הברך",
            "injuredBodyPart": "ברך ימין",
            "signature": "נועה",
            "formFillingDate": "05032024",
            "formReceiptDateAtClinic": "06032024",
            "healthFundMember": "מכבי",
        },
    },
    {
        "id": "syn_en_full",
        "language": "en",
        "values": {
            "lastName": "Abramson",
            "firstName": "Daniel",
            "idNumber": make_valid_israeli_id("01234567"),
            "gender": "זכר",
            "dateOfBirth": "15111979",
            "street": "Herzl",
            "houseNumber": "12",
            "apartment": "5",
            "city": "Haifa",
            "postalCode": "3303112",
            "mobilePhone": "0547654321",
            "jobType": "Electrician",
            "dateOfInjury": "21062023",
            "timeOfInjury": "14:10",
            "accidentLocation": "אחר",
            "accidentAddress": "Hanamal 12 Haifa",
            "accidentDescription": "Fell from a ladder while installing lights",
            "injuredBodyPart": "Right wrist",
            "signature": "D. Abramson",
            "formFillingDate": "22062023",
            "healthFundMember": "כללית",
        },
    },
    {
        "id": "syn_he_partial",
        "language": "he",
        "values": {
            "lastName": "שושני",
            "firstName": "אביגיל",
            "idNumber": make_valid_israeli_id("20202020"),
            "dateOfBirth": "01012000",
            "gender": "נקבה",
        },
    },
    {
        "id": "syn_he_invalid",
        "language": "he",
        "values": {
            "lastName": "מזרחי",
            "firstName": "איתן",
            "idNumber": "123456789",
            "gender": "זכר",
            "dateOfBirth": "31021990",
            "mobilePhone": "052123456",
            "dateOfInjury": "10102022",
            "timeOfInjury": "25:61",
            "healthFundMember": "מאוחדת",
        },
    },
]


def main() -> None:
    _font()
    for d in ("forms", "ground_truth", "ocr_replay"):
        (HERE / d).mkdir(exist_ok=True)
    for case in CASES:
        pdf = render(case)
        (HERE / "forms" / f"{case['id']}.pdf").write_bytes(pdf)
        page = pdfium.PdfDocument(pdf)[0]
        img = page.render(scale=2.0).to_pil().convert("RGB")
        jbuf = io.BytesIO()
        img.save(jbuf, format="JPEG", quality=88)
        jpg = jbuf.getvalue()
        (HERE / "forms" / f"{case['id']}.jpg").write_bytes(jpg)
        replay = layout_to_json(pdf_text_layout(pdf))
        replay["source"] = "mock:replay"
        (HERE / "ocr_replay" / f"{hashlib.sha256(jpg).hexdigest()}.json").write_text(
            json.dumps(replay, ensure_ascii=False), encoding="utf-8"
        )
        gt = {
            "document": f"evals/fixtures/forms/{case['id']}.(pdf|jpg)",
            "language": case["language"],
            "labeled_by": "constructed (synthetic values drawn by the generator)",
            "expected": expected(case["values"]),
        }
        (HERE / "ground_truth" / f"{case['id']}.json").write_text(
            json.dumps(gt, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print("wrote", case["id"])


if __name__ == "__main__":
    main()
