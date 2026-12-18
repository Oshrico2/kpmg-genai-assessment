"""UNSEEN hold-out forms on the real form-283 layout (scan-like images), for overfitting checks.

    python -m evals.fixtures.make_unseen_forms      # needs local phase1_data/283_raw.pdf

Renders the blank form page 1, writes synthetic values/ticks at the field positions, saves JPG and an image-only PDF
(no text layer -> requires real OCR). Output is git-ignored (embeds the supplied blank form):
evals/private/unseen/forms/*.{jpg,pdf} and evals/private/unseen/ground_truth/*.json.
These documents were created AFTER all tuning and are used only for final measurement.
"""

from __future__ import annotations

import json
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFont

from shared.contracts.extraction import empty_form, set_leaf
from shared.privacy.israeli_id import make_valid_israeli_id

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "evals" / "private" / "unseen"
FONT = "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"
SCALE = 2.0


def he(s: str) -> bool:
    return any("֐" <= c <= "׿" for c in s)


class Canvas:
    def __init__(self):
        page = pdfium.PdfDocument(str(ROOT / "phase1_data" / "283_raw.pdf"))[0]
        self.img = page.render(scale=SCALE).to_pil().convert("RGB")
        self.W, self.H = self.img.size
        self.d = ImageDraw.Draw(self.img)
        self.f = ImageFont.truetype(FONT, 22)

    def px(self, x: float, y: float) -> tuple[float, float]:
        return x / 1000 * self.W, y / 1000 * self.H

    def text_rtl(self, text: str, x_right: float, y: float) -> None:
        """Words laid out right-to-left; Hebrew words drawn reversed (visual order)."""
        xr, yy = self.px(x_right, y)
        for word in text.split():
            shown = word  # this Pillow build shapes bidi text itself (libraqm)
            w = self.d.textlength(shown, font=self.f)
            self.d.text((xr - w, yy), shown, font=self.f, fill=(20, 20, 120))
            xr -= w + 10

    def text_ltr(self, text: str, x_left: float, y: float) -> None:
        self.d.text(self.px(x_left, y), text, font=self.f, fill=(20, 20, 120))

    def boxes(self, digits: str, x0: float, step: float, y: float) -> None:
        for i, ch in enumerate(digits):
            if ch != " ":
                self.text_ltr(ch, x0 + i * step + 3, y)

    def tick(self, x: float, y: float) -> None:
        pts = [self.px(x + 1, y + 5), self.px(x + 4, y + 10), self.px(x + 12, y - 2)]
        self.d.line(pts, fill=(20, 20, 120), width=4)


CHECK = {
    "זכר": (823, 354),
    "נקבה": (742, 354),
    "במפעל": (787, 579),
    "אחר": (187, 579),
    "כללית": (668, 892),
    "מאוחדת": (595, 892),
    "מכבי": (507, 892),
    "לאומית": (441, 892),
}


def render(v: dict) -> Image.Image:
    c = Canvas()
    if v.get("formFillingDate"):
        c.boxes(v["formFillingDate"], 102, 25.9, 104)
    if v.get("formReceiptDateAtClinic"):
        c.boxes(v["formReceiptDateAtClinic"], 345, 25.3, 104)
    if v.get("dateOfInjury"):
        c.boxes(v["dateOfInjury"], 404, 23.3, 207)
    if v.get("lastName"):
        c.text_rtl(v["lastName"], 729, 300) if he(v["lastName"]) else c.text_ltr(v["lastName"], 660, 300)
    if v.get("firstName"):
        c.text_rtl(v["firstName"], 470, 300) if he(v["firstName"]) else c.text_ltr(v["firstName"], 409, 300)
    if v.get("idNumber"):
        c.boxes(v["idNumber"], 115, 28.6, 300)
    if v.get("dateOfBirth"):
        c.boxes(v["dateOfBirth"], 279, 23.1, 344)
    a = v.get("address", {})
    if a.get("street"):
        c.text_rtl(a["street"], 728, 422) if he(a["street"]) else c.text_ltr(a["street"], 655, 422)
    for key, x in (("houseNumber", 574), ("entrance", 526), ("apartment", 410), ("postalCode", 79)):
        if a.get(key):
            c.text_ltr(a[key], x, 422)
    if a.get("city"):
        c.text_rtl(a["city"], 255, 422) if he(a["city"]) else c.text_ltr(a["city"], 175, 422)
    if v.get("landlinePhone"):
        c.boxes(v["landlinePhone"], 592, 24.0, 466)
    if v.get("mobilePhone"):
        c.boxes(v["mobilePhone"], 168, 24.0, 466)
    if v.get("injuryDateText"):
        c.text_ltr(v["injuryDateText"], 691, 536)
    if v.get("timeOfInjury"):
        c.text_ltr(v["timeOfInjury"], 521, 536)
    if v.get("jobType"):
        c.text_rtl(v["jobType"], 240, 536) if he(v["jobType"]) else c.text_ltr(v["jobType"], 100, 536)
    for key, xr, y in (
        ("accidentAddress", 240, 612),
        ("accidentDescription", 600, 634),
        ("injuredBodyPart", 795, 690),
    ):
        if v.get(key):
            c.text_rtl(v[key], xr, y) if he(v[key]) else c.text_ltr(v[key], 90 if xr < 700 else 560, y)
    if v.get("applicantName"):
        c.text_rtl(v["applicantName"], 760, 815)
    if v.get("signature"):
        c.text_rtl(v["signature"], 150, 815) if he(v["signature"]) else c.text_ltr(v["signature"], 70, 815)
    for key in ("gender", "accidentLocation", "healthFundMember"):
        if v.get(key):
            c.tick(*CHECK[v[key]])
    return c.img


def expected(v: dict) -> dict:
    out = empty_form()
    for k in (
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
    ):
        if v.get(k):
            out[k] = v[k]
    for k, val in v.get("address", {}).items():
        out["address"][k] = val
    for k in ("dateOfBirth", "dateOfInjury", "formFillingDate", "formReceiptDateAtClinic"):
        if v.get(k):
            set_leaf(out, f"{k}.day", v[k][:2])
            set_leaf(out, f"{k}.month", v[k][2:4])
            set_leaf(out, f"{k}.year", v[k][4:])
    if v.get("healthFundMember"):
        out["medicalInstitutionFields"]["healthFundMember"] = v["healthFundMember"]
    return out


CASES = [
    (
        "unseen_he_full",
        "jpg",
        {
            "lastName": "אלמוג",
            "firstName": "תמר",
            "idNumber": make_valid_israeli_id("05551234"),
            "gender": "נקבה",
            "dateOfBirth": "12071985",
            "address": {
                "street": "הגפן",
                "houseNumber": "23",
                "apartment": "7",
                "city": "פתח תקווה",
                "postalCode": "4951234",
            },
            "mobilePhone": "0541112233",
            "jobType": "קופאית",
            "dateOfInjury": "09112023",
            "injuryDateText": "09.11.2023",
            "timeOfInjury": "07:30",
            "accidentLocation": "במפעל",
            "accidentAddress": "הרצל 10 חולון",
            "accidentDescription": "החלקתי על שמן במחסן ונפלתי",
            "injuredBodyPart": "גב תחתון",
            "signature": "תמר",
            "applicantName": "תמר אלמוג",
            "formFillingDate": "10112023",
            "formReceiptDateAtClinic": "12112023",
            "healthFundMember": "מכבי",
        },
    ),
    (
        "unseen_en_full",
        "pdf",
        {
            "lastName": "Goldberg",
            "firstName": "Ethan",
            "idNumber": make_valid_israeli_id("02222222"),
            "gender": "זכר",
            "dateOfBirth": "03041992",
            "address": {
                "street": "Rothschild",
                "houseNumber": "45",
                "entrance": "3",
                "apartment": "12",
                "city": "Tel Aviv",
                "postalCode": "6688101",
            },
            "landlinePhone": "036001122",
            "mobilePhone": "0529876543",
            "jobType": "Courier",
            "dateOfInjury": "15012024",
            "injuryDateText": "15.01.2024",
            "timeOfInjury": "14:20",
            "accidentLocation": "אחר",
            "accidentAddress": "Allenby 80 Tel Aviv",
            "accidentDescription": "Hit by a door while delivering a parcel",
            "injuredBodyPart": "Left shoulder",
            "formFillingDate": "16012024",
            "healthFundMember": "כללית",
        },
    ),
    (
        "unseen_he_sparse",
        "jpg",
        {
            "lastName": "שטרן",
            "firstName": "נגה",
            "idNumber": make_valid_israeli_id("31313131"),
            "gender": "נקבה",
            "dateOfBirth": "28022001",
            "dateOfInjury": "05052024",
        },
    ),
]


def main() -> None:
    (OUT / "forms").mkdir(parents=True, exist_ok=True)
    (OUT / "ground_truth").mkdir(parents=True, exist_ok=True)
    for name, ext, v in CASES:
        img = render(v)
        path = OUT / "forms" / f"{name}.{ext}"
        if ext == "jpg":
            img.save(path, "JPEG", quality=85)
        else:
            img.save(path, "PDF", resolution=144.0)  # image-only PDF (no text layer)
        gt = {
            "document": str(path.relative_to(ROOT)),
            "labeled_by": "constructed (synthetic values drawn)",
            "split": "unseen hold-out (created after tuning)",
            "expected": expected(v),
        }
        (OUT / "ground_truth" / f"{name}.json").write_text(
            json.dumps(gt, ensure_ascii=False, indent=1), "utf-8"
        )
        print("wrote", path.relative_to(ROOT))


if __name__ == "__main__":
    main()
