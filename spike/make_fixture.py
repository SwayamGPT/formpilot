"""Generate the synthetic I-90-shaped fixture PDF used for offline tests and CI.

THIS IS NOT AN OFFICIAL USCIS FORM. Its item numbering and field structure are
modeled loosely on Form I-90 so that the pipeline can be exercised end to end
without network access. The official edition must be inspected separately
(see docs/PDF_COMPATIBILITY.md).

The fixture deliberately includes the awkward PDF features a real government
form tends to have, so the spike and the verifier are exercised honestly:

* a hybrid AcroForm + (stub) XFA packet,
* text fields, checkboxes, radio groups,
* one text field with several widgets on different pages (repeated A-Number header),
* a /Sig signature field (unsupported for filling),
* a read-only "barcode" field (computed by Adobe in the real form; unsupported here).

Usage:  python spike/make_fixture.py forms/fixture/i-90-fixture.pdf
"""

from __future__ import annotations

import io
import sys
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    StreamObject,
    TextStringObject,
)
from reportlab.lib.colors import Color, black, white
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = letter
LEFT = 40
LABEL_W = 230
FIELD_X = LEFT + LABEL_W
ROW_H = 21
FIELD_H = 15
BORDER = Color(0.35, 0.35, 0.45)
FILL = Color(0.93, 0.95, 1.0)


@dataclass
class Text:
    name: str
    width: float = 200
    readonly: bool = False


@dataclass
class Check:
    name: str
    caption: str


@dataclass
class Radio:
    name: str
    options: list[tuple[str, str]]  # (export value, caption)


@dataclass
class Row:
    label: str
    widgets: list[Text | Check | Radio] = field(default_factory=list)


@dataclass
class Heading:
    text: str


Item = Row | Heading

PAGES: list[list[Item]] = [
    [
        Heading("Part 1. Information About You"),
        Row("1. Alien Registration Number (A-Number)", [Text("P1_Line1_ANumber", 140)]),
        Row("2. USCIS Online Account Number (if any)", [Text("P1_Line2_AcctNumber", 140)]),
        Row("3.a. Family Name (Last Name)", [Text("P1_Line3a_FamilyName")]),
        Row("3.b. Given Name (First Name)", [Text("P1_Line3b_GivenName")]),
        Row("3.c. Middle Name", [Text("P1_Line3c_MiddleName")]),
        Row("4. Name legally changed since card was issued?",
            [Radio("P1_Line4_NameChanged", [("Y", "Yes"), ("N", "No")])]),
        Heading("Name exactly as it appears on your card (if changed)"),
        Row("5.a. Family Name (Last Name)", [Text("P1_Line5a_FamilyName")]),
        Row("5.b. Given Name (First Name)", [Text("P1_Line5b_GivenName")]),
        Row("5.c. Middle Name", [Text("P1_Line5c_MiddleName")]),
        Heading("Mailing Address"),
        Row("6.a. In Care Of Name", [Text("P1_Line6a_InCareOf")]),
        Row("6.b. Street Number and Name", [Text("P1_Line6b_Street", 260)]),
        Row("6.c. Apt. / Ste. / Flr.",
            [Radio("P1_Line6c_UnitType", [("APT", "Apt."), ("STE", "Ste."), ("FLR", "Flr.")]),
             Text("P1_Line6c_UnitNumber", 60)]),
        Row("6.d. City or Town", [Text("P1_Line6d_City")]),
        Row("6.e. State / 6.f. ZIP Code",
            [Text("P1_Line6e_State", 40), Text("P1_Line6f_ZipCode", 90)]),
        Row("6.g. Province / 6.h. Postal Code",
            [Text("P1_Line6g_Province", 120), Text("P1_Line6h_PostalCode", 90)]),
        Row("6.i. Country", [Text("P1_Line6i_Country")]),
        Heading("Physical Address (if different from mailing address)"),
        Row("7.a. Street Number and Name", [Text("P1_Line7a_Street", 260)]),
        Row("7.b. Apt. / Ste. / Flr.",
            [Radio("P1_Line7b_UnitType", [("APT", "Apt."), ("STE", "Ste."), ("FLR", "Flr.")]),
             Text("P1_Line7b_UnitNumber", 60)]),
        Row("7.c. City or Town", [Text("P1_Line7c_City")]),
        Row("7.d. State / 7.e. ZIP Code",
            [Text("P1_Line7d_State", 40), Text("P1_Line7e_ZipCode", 90)]),
        Row("7.f. Province / 7.g. Postal Code",
            [Text("P1_Line7f_Province", 120), Text("P1_Line7g_PostalCode", 90)]),
        Row("7.h. Country", [Text("P1_Line7h_Country")]),
    ],
    [
        Heading("Part 1. Information About You (continued)"),
        Row("8. Gender", [Radio("P1_Line8_Gender", [("M", "Male"), ("F", "Female")])]),
        Row("9. Date of Birth (mm/dd/yyyy)", [Text("P1_Line9_DateOfBirth", 100)]),
        Row("10. City/Town/Village of Birth", [Text("P1_Line10_CityOfBirth")]),
        Row("11. Country of Birth", [Text("P1_Line11_CountryOfBirth")]),
        Row("12. Mother's Given Name", [Text("P1_Line12_MotherGivenName")]),
        Row("13. Father's Given Name", [Text("P1_Line13_FatherGivenName")]),
        Row("14. Class of Admission", [Text("P1_Line14_ClassOfAdmission", 80)]),
        Row("15. Date of Admission (mm/dd/yyyy)", [Text("P1_Line15_DateOfAdmission", 100)]),
        Row("16. U.S. Social Security Number (if any)", [Text("P1_Line16_SSN", 120)]),
        Heading("Part 2. Application Type"),
        Row("1. My status is:",
            [Radio("P2_Line1_Status", [("LPR", "Permanent resident"),
                                       ("COMMUTER", "Commuter"),
                                       ("CONDITIONAL", "Conditional")])]),
        Heading("Section A. (Permanent residents and commuters only)"),
        Row("2.a.1. Card lost, stolen, or destroyed", [Check("P2_Line2a1_LostStolen", "")]),
        Row("2.a.2. Card issued but never received", [Check("P2_Line2a2_NeverReceived", "")]),
        Row("2.a.3. Card mutilated", [Check("P2_Line2a3_Mutilated", "")]),
        Row("2.a.4. Card has incorrect data (DHS error)", [Check("P2_Line2a4_DHSError", "")]),
        Row("2.a.5. Name or biographic info changed", [Check("P2_Line2a5_NameChange", "")]),
        Row("2.a.6. Card expired or expires within 6 months", [Check("P2_Line2a6_Expired", "")]),
        Row("2.a.7. Reached 14th birthday", [Check("P2_Line2a7_Turned14", "")]),
        Heading("Section B. (Conditional permanent residents only)"),
        Row("2.b.1. Card lost, stolen, or destroyed", [Check("P2_Line2b1_LostStolen", "")]),
        Row("2.b.2. Card issued but never received", [Check("P2_Line2b2_NeverReceived", "")]),
        Row("2.b.3. Card mutilated", [Check("P2_Line2b3_Mutilated", "")]),
        Row("2.b.4. Card has incorrect data (DHS error)", [Check("P2_Line2b4_DHSError", "")]),
        Row("2.b.5. Name or biographic info changed", [Check("P2_Line2b5_NameChange", "")]),
    ],
    [
        Heading("Part 3. Processing Information"),
        Row("1. Location where you applied for visa / adjustment", [Text("P3_Line1_LocationApplied")]),
        Row("2. Location where visa issued / status adjusted", [Text("P3_Line2_LocationIssued")]),
        Row("3.a. Destination in U.S. at time of admission", [Text("P3_Line3a_Destination")]),
        Row("3.b. Port of Entry", [Text("P3_Line3b_PortOfEntry")]),
        Row("4. Ever in exclusion/deportation/removal proceedings?",
            [Radio("P3_Line4_Removal", [("Y", "Yes"), ("N", "No")])]),
        Row("5. Filed Form I-407 or found to have abandoned status?",
            [Radio("P3_Line5_Abandoned", [("Y", "Yes"), ("N", "No")])]),
        Heading("Biographic Information"),
        Row("6. Ethnicity", [Radio("P3_Line6_Ethnicity", [("HISP", "Hispanic or Latino"),
                                                         ("NOTHISP", "Not Hispanic or Latino")])]),
        Row("7. Race", [Check("P3_Line7_White", "White"), Check("P3_Line7_Asian", "Asian"),
                        Check("P3_Line7_Black", "Black")]),
        Row("", [Check("P3_Line7_NativeAmerican", "Am. Indian/Alaska Native"),
                 Check("P3_Line7_PacificIslander", "Pacific Islander")]),
        Row("8. Height (feet / inches)", [Text("P3_Line8_HeightFeet", 30), Text("P3_Line8_HeightInches", 30)]),
        Row("9. Weight (pounds)", [Text("P3_Line9_Weight", 50)]),
        Row("10. Eye Color", [Radio("P3_Line10_EyeColor", [("BLK", "Blk"), ("BLU", "Blu"), ("BRO", "Bro"),
                                                         ("GRY", "Gry"), ("GRN", "Grn"), ("HAZ", "Haz")])]),
        Row("11. Hair Color", [Radio("P3_Line11_HairColor", [("BAL", "Bald"), ("BLK", "Blk"), ("BLN", "Bln"),
                                                           ("BRO", "Bro"), ("GRY", "Gry"), ("RED", "Red")])]),
        Heading("Part 4. Accommodations for Individuals With Disabilities"),
        Row("1. Are you requesting an accommodation?",
            [Radio("P4_Line1_Accommodation", [("Y", "Yes"), ("N", "No")])]),
    ],
    [
        Heading("Part 5. Applicant's Statement, Contact Information, Signature"),
        Row("1.a. I can read and understand English", [Check("P5_Line1a_ReadsEnglish", "")]),
        Row("1.b. Read to me by interpreter in (language)",
            [Check("P5_Line1b_Interpreter", ""), Text("P5_Line1b_Language", 140)]),
        Row("2. Prepared by a preparer (name)", [Check("P5_Line2_Preparer", ""), Text("P5_Line2_PreparerName", 160)]),
        Row("3. Daytime Telephone Number", [Text("P5_Line3_DaytimePhone", 120)]),
        Row("4. Mobile Telephone Number (if any)", [Text("P5_Line4_MobilePhone", 120)]),
        Row("5. Email Address (if any)", [Text("P5_Line5_Email", 220)]),
        Row("6.a. Applicant's Signature", []),  # /Sig widget added after reportlab
        Row("6.b. Date of Signature (mm/dd/yyyy)", [Text("P5_Line6b_SignatureDate", 100)]),
        Heading("Part 6. Interpreter's Contact Information and Certification"),
        Row("1.a. Interpreter's Family Name", [Text("P6_Line1a_FamilyName")]),
        Row("1.b. Interpreter's Given Name", [Text("P6_Line1b_GivenName")]),
        Row("2. Business or Organization Name", [Text("P6_Line2_OrgName")]),
        Row("3.a. Interpreter's Signature", [Text("P6_Line3a_Signature")]),
        Row("3.b. Date of Signature", [Text("P6_Line3b_SignatureDate", 100)]),
        Heading("Part 7. Preparer's Contact Information and Certification"),
        Row("1.a. Preparer's Family Name", [Text("P7_Line1a_FamilyName")]),
        Row("1.b. Preparer's Given Name", [Text("P7_Line1b_GivenName")]),
        Row("2.a. Preparer's Signature", [Text("P7_Line2a_Signature")]),
        Row("2.b. Date of Signature", [Text("P7_Line2b_SignatureDate", 100)]),
    ],
]

BANNER = "SYNTHETIC TEST FIXTURE - NOT AN OFFICIAL USCIS FORM - DO NOT FILE"


def _draw_page(c: canvas.Canvas, page_no: int, items: list[Item], sig_rect: list[float]) -> None:
    c.setFillColor(Color(0.75, 0.1, 0.1))
    c.setFont("Helvetica-Bold", 9)
    c.drawString(LEFT, PAGE_H - 28, BANNER)
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(LEFT, PAGE_H - 46, "Form I-90-shaped fixture: Application to Replace Permanent Resident Card")
    c.setFont("Helvetica", 8)
    c.drawRightString(PAGE_W - LEFT, PAGE_H - 28, f"Fixture edition fixture-2026-11 | Page {page_no} of {len(PAGES)}")
    if page_no > 1:
        c.drawString(PAGE_W - 230, PAGE_H - 62, "A-Number:")  # repeated header widget drawn later
    y = PAGE_H - 82
    form = c.acroForm
    for item in items:
        if isinstance(item, Heading):
            y -= 6
            c.setFillColor(Color(0.15, 0.2, 0.4))
            c.rect(LEFT, y - 3, PAGE_W - 2 * LEFT, 15, stroke=0, fill=1)
            c.setFillColor(white)
            c.setFont("Helvetica-Bold", 9.5)
            c.drawString(LEFT + 4, y + 1, item.text)
            c.setFillColor(black)
            y -= ROW_H
            continue
        c.setFont("Helvetica", 8.5)
        c.drawString(LEFT, y + 3, item.label)
        if item.label.startswith("6.a. Applicant's Signature"):
            sig_rect.extend([FIELD_X, y - 1, FIELD_X + 260, y - 1 + FIELD_H])
            c.setStrokeColor(BORDER)
            c.line(FIELD_X, y - 1, FIELD_X + 260, y - 1)
        x = FIELD_X
        for w in item.widgets:
            if isinstance(w, Text):
                form.textfield(name=w.name, tooltip=w.name, x=x, y=y - 1, width=w.width, height=FIELD_H,
                               borderColor=BORDER, fillColor=FILL, textColor=black, forceBorder=True,
                               fontName="Helvetica", fontSize=9, borderWidth=0.6,
                               fieldFlags="readOnly" if w.readonly else "")
                x += w.width + 10
            elif isinstance(w, Check):
                form.checkbox(name=w.name, tooltip=w.name, x=x, y=y - 1, size=11, buttonStyle="check",
                              borderColor=BORDER, fillColor=FILL, textColor=black, forceBorder=True,
                              checked=False, borderWidth=0.6)
                if w.caption:
                    c.setFont("Helvetica", 7.5)
                    c.drawString(x + 14, y + 1, w.caption)
                x += 14 + (c.stringWidth(w.caption, "Helvetica", 7.5) + 12 if w.caption else 6)
            else:
                for export, caption in w.options:
                    form.radio(name=w.name, tooltip=w.name, value=export, selected=False, x=x, y=y - 1,
                               size=11, buttonStyle="circle", borderColor=BORDER, fillColor=FILL,
                               textColor=black, forceBorder=True, borderWidth=0.6)
                    c.setFont("Helvetica", 7.5)
                    c.drawString(x + 14, y + 1, caption)
                    x += 14 + c.stringWidth(caption, "Helvetica", 7.5) + 10
        y -= ROW_H
    # read-only barcode placeholder (computed by Adobe scripts in the real form)
    if page_no == len(PAGES):
        c.setFont("Helvetica", 7)
        c.drawString(LEFT, 52, "2D barcode (computed by Adobe XFA scripts in the official form):")
        form.textfield(name="BarcodeField1", tooltip="PDF417 barcode", x=LEFT, y=20, width=300, height=28,
                       borderColor=BORDER, fillColor=white, textColor=black, forceBorder=True,
                       fontName="Helvetica", fontSize=6, borderWidth=0.6, fieldFlags="readOnly")


def _widget(page_ref: object, rect: list[float], extra: dict[str, object]) -> DictionaryObject:
    d = DictionaryObject()
    d[NameObject("/Type")] = NameObject("/Annot")
    d[NameObject("/Subtype")] = NameObject("/Widget")
    d[NameObject("/Rect")] = ArrayObject([FloatObject(v) for v in rect])
    d[NameObject("/F")] = NumberObject(4)
    d[NameObject("/P")] = page_ref  # type: ignore[assignment]
    for k, v in extra.items():
        d[NameObject(k)] = v  # type: ignore[assignment]
    return d


def build(out_path: Path) -> None:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, invariant=1)
    c.setTitle("I-90-shaped synthetic fixture (NOT an official USCIS form)")
    c.setAuthor("formpilot spike/make_fixture.py")
    sig_rect: list[float] = []
    for i, items in enumerate(PAGES, start=1):
        _draw_page(c, i, items, sig_rect)
        c.showPage()
    c.save()

    reader = PdfReader(io.BytesIO(buf.getvalue()))
    writer = PdfWriter(clone_from=reader)
    acro = writer._root_object["/AcroForm"]
    fields = acro["/Fields"]

    # 1) multi-widget field: repeated A-Number header on pages 2..N
    parent = DictionaryObject()
    parent[NameObject("/FT")] = NameObject("/Tx")
    parent[NameObject("/T")] = TextStringObject("Header_ANumber")
    parent[NameObject("/DA")] = TextStringObject("/Helv 9 Tf 0 g")
    parent_ref = writer._add_object(parent)
    kids = ArrayObject()
    for page in writer.pages[1:]:
        w = _widget(page.indirect_reference, [PAGE_W - 180, PAGE_H - 66, PAGE_W - 40, PAGE_H - 52],
                    {"/Parent": parent_ref, "/MK": DictionaryObject({NameObject("/BC"): ArrayObject(
                        [FloatObject(0.35), FloatObject(0.35), FloatObject(0.45)])})})
        ref = writer._add_object(w)
        kids.append(ref)
        page.setdefault(NameObject("/Annots"), ArrayObject()).append(ref)  # type: ignore[union-attr]
    parent[NameObject("/Kids")] = kids
    fields.append(parent_ref)

    # 2) signature field (/Sig) for the applicant
    last = writer.pages[-1]
    sig = _widget(last.indirect_reference, sig_rect, {
        "/FT": NameObject("/Sig"), "/T": TextStringObject("P5_Line6a_Signature")})
    sig_ref = writer._add_object(sig)
    last.setdefault(NameObject("/Annots"), ArrayObject()).append(sig_ref)  # type: ignore[union-attr]
    fields.append(sig_ref)

    # 3) stub XFA packet => hybrid AcroForm + XFA, like many USCIS forms
    def stream(data: str) -> object:
        s = StreamObject()
        s.set_data(data.encode())
        return writer._add_object(s)

    acro[NameObject("/XFA")] = ArrayObject([
        TextStringObject("preamble"), stream('<xdp:xdp xmlns:xdp="http://ns.adobe.com/xdp/">'),
        TextStringObject("template"), stream('<template xmlns="http://www.xfa.org/schema/xfa-template/3.3/">'
                                             '<!-- stub: fixture only --></template>'),
        TextStringObject("datasets"), stream('<xfa:datasets xmlns:xfa="http://www.xfa.org/schema/xfa-data/1.0/">'
                                             '<xfa:data><form1/></xfa:data></xfa:datasets>'),
        TextStringObject("postamble"), stream("</xdp:xdp>"),
    ])
    acro[NameObject("/NeedAppearances")] = BooleanObject(False)
    writer.add_metadata({"/Subject": BANNER, "/Producer": "formpilot fixture generator"})
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as fh:
        writer.write(fh)


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "forms/fixture/i-90-fixture.pdf")
    build(target)
    print(f"wrote {target}")
