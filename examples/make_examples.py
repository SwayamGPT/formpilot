"""Generate the fictional demo inputs (reproducibly).

ALL PEOPLE AND DATA HERE ARE FICTIONAL. Phone numbers use the reserved 555-01xx range and
email addresses use example.com. Evidence documents are generated text PDFs stamped FICTIONAL SPECIMEN;
FormPilot extracts their values (src/formpilot/loaders/documents.py).

Scenarios
  exemplar       clean intake + consistent PR-card evidence          -> READY_FOR_REVIEW
  with_errors    future DOB, malformed A-Number, missing physical    -> BLOCKED (validation)
  conflict       clean intake + PR-card evidence that disagrees      -> BLOCKED (source conflict)
  name_change    name changed, card shows prior name, no name-change
                 document in the evidence set                        -> REVIEW_REQUIRED
  conditional    conditional resident with an expiring 2-year card   -> BLOCKED (eligibility flag)

Usage: python examples/make_examples.py [output_dir]   (default: examples/)
"""

from __future__ import annotations

import datetime as dt
import io
import os
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

# openpyxl serialises XML differently when lxml is installed, which would make the workbook bytes (and so every
# package id) depend on the machine. Force its built-in writer; this must happen before openpyxl is imported.
os.environ["OPENPYXL_LXML"] = "False"

import openpyxl.xml  # noqa: E402
import yaml  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Alignment, Font, PatternFill  # noqa: E402
from openpyxl.worksheet.datavalidation import DataValidation  # noqa: E402

if openpyxl.xml.LXML:
    raise RuntimeError("openpyxl was imported with lxml before make_examples; generated workbooks would not be "
                       "reproducible. Import make_examples first, or set OPENPYXL_LXML=False.")

ROOT = Path(__file__).resolve().parents[1]
FIXED_TIME = dt.datetime(2026, 11, 1, 9, 0, 0)

BASE: dict[str, Any] = {
    # Client
    "a_number": "A-000-123-456",
    "uscis_account_number": None,
    "family_name": "Fictitia",
    "given_name": "Maria",
    "middle_name": "Elena",
    "name_changed": "No",
    "prior_family_name": None,
    "prior_given_name": None,
    "prior_middle_name": None,
    "gender": "Female",
    "date_of_birth": dt.date(1990, 1, 1),
    "city_of_birth": "Porto",
    "country_of_birth": "Portugal",
    "country_of_citizenship": "Portugal",
    "mother_given_name": "Ana",
    "father_given_name": "Jose",
    "ssn": None,
    # Addresses
    "mailing_in_care_of": None,
    "mailing_street": "123 Example Street",
    "mailing_unit_type": "Apt",
    "mailing_unit_number": "4B",
    "mailing_city": "Springfield",
    "mailing_state": "IL",
    "mailing_zip": "62701",
    "physical_same_as_mailing": "Yes",
    "physical_street": None,
    "physical_unit_type": None,
    "physical_unit_number": None,
    "physical_city": None,
    "physical_state": None,
    "physical_zip": None,
    # Card
    "residence_status": "LPR",
    "application_reason": "lost_stolen_destroyed",
    "card_expiration_date": dt.date(2032, 6, 19),
    "class_of_admission": "IR1",
    "date_of_admission": dt.date(2015, 6, 20),
    "location_applied": "Lisbon, Portugal",
    "location_issued": "Lisbon, Portugal",
    "destination_in_us": "Springfield, IL",
    "port_of_entry": "New York, NY",
    "ever_in_removal_proceedings": "No",
    "filed_i407_or_abandoned": "No",
    # Biographics
    "ethnicity": "Not Hispanic or Latino",
    "race": "White",
    "height_feet": 5,
    "height_inches": 6,
    "weight_lbs": 140,
    "eye_color": "Brown",
    "hair_color": "Brown",
    # Contact
    "daytime_phone": "(217) 555-0147",
    "mobile_phone": "(217) 555-0148",
    "email": "maria.fictitia@example.com",
    "reads_english": "Yes",
    "interpreter_used": "No",
    "interpreter_language": None,
    "interpreter_family_name": None,
    "interpreter_given_name": None,
    "interpreter_org": None,
    "preparer_used": "No",
    "preparer_family_name": None,
    "preparer_given_name": None,
    "accommodation_requested": "No",
}

SOURCE_NOTES = {
    "a_number": "Client interview; copy of lost card (DOC-001)",
    "family_name": "Client interview",
    "date_of_birth": "Client interview; PR card (DOC-001)",
    "class_of_admission": "PR card (DOC-001)",
    "date_of_admission": "PR card (DOC-001)",
}

#: What the fictional permanent resident card shows (the scenario overrides some of it).
PR_CARD: dict[str, Any] = {
    "a_number": "A000123456", "family_name": "FICTITIA", "given_name": "MARIA", "category": "IR1",
    "country_of_birth": "PORTUGAL", "date_of_birth": dt.date(1990, 1, 1), "sex": "F",
    "card_expires": dt.date(2032, 6, 19), "resident_since": dt.date(2015, 6, 20),
}


def _schema() -> dict[str, Any]:
    with (ROOT / "schemas" / "intake.schema.yaml").open(encoding="utf-8") as fh:
        data: dict[str, Any] = yaml.safe_load(fh)
    return data


def _reproducible_zip(data: bytes) -> bytes:
    """Same workbook data -> same bytes. openpyxl stamps every zip entry with the current time (and the host
    OS), so regenerating the examples used to change their SHA-256 and therefore every package id."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            info = zipfile.ZipInfo(item.filename, date_time=FIXED_TIME.timetuple()[:6])
            info.compress_type = zipfile.ZIP_STORED  # no dependence on the zlib build (Windows vs Linux)
            info.create_system = 3  # same value on Windows, macOS and Linux
            info.external_attr = 0o644 << 16
            content = src.read(item.filename)
            if item.filename == "docProps/core.xml":  # openpyxl stamps "modified" with the save time
                stamp = FIXED_TIME.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
                content = re.sub(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)", rb"\g<1>" + stamp + rb"\g<2>",
                                 content)
            dst.writestr(info, content)
    return out.getvalue()


def write_workbook(path: Path, overrides: dict[str, Any] | None = None) -> Path:
    """Write an intake workbook. ``overrides`` may set a key to a value or to None (blank)."""
    values = {**BASE, **(overrides or {})}
    schema = _schema()
    wb = Workbook()
    readme = wb.active
    readme.title = "README"
    readme["A1"] = "FormPilot intake workbook - FICTIONAL DEMO DATA"
    readme["A1"].font = Font(bold=True, size=14, color="B00020")
    lines = [
        "Every person, number and address in this workbook is invented for demonstration.",
        "Columns: A = field label, B = value, C = source document / note, D = machine key (do not edit).",
        "Dates may be entered as dates or as YYYY-MM-DD. Yes/No fields accept Yes or No.",
        "Formulas are rejected by FormPilot: enter literal values only.",
    ]
    for i, line in enumerate(lines, start=3):
        readme[f"A{i}"] = line
    readme.column_dimensions["A"].width = 100
    head_fill = PatternFill("solid", fgColor="1F2A55")
    for sheet, rows in schema["sheets"].items():
        ws = wb.create_sheet(sheet)
        for col, title in zip("ABCD", ["Field", "Value", "Source document / note", "Key"], strict=True):
            c = ws[f"{col}1"]
            c.value = title
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = head_fill
        for i, spec in enumerate(rows, start=2):
            key = spec["key"]
            ws[f"A{i}"] = spec["label"]
            v = values.get(key)
            ws[f"B{i}"] = v
            if isinstance(v, dt.date):
                ws[f"B{i}"].number_format = "yyyy-mm-dd"
            ws[f"C{i}"] = SOURCE_NOTES.get(key)
            ws[f"D{i}"] = key
            ws[f"D{i}"].font = Font(color="808080", italic=True)
            choices = spec.get("values") if spec["type"] == "enum" else ["Yes", "No"] if spec["type"] == "boolean" \
                else None
            if choices:
                dv = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', allow_blank=True)
                ws.add_data_validation(dv)
                dv.add(f"B{i}")
        ws.column_dimensions["A"].width = 48
        ws.column_dimensions["B"].width = 34
        ws.column_dimensions["C"].width = 42
        ws.column_dimensions["D"].width = 28
        for row in ws.iter_rows(min_row=2):
            row[1].alignment = Alignment(horizontal="left")
    wb.properties.creator = "formpilot examples/make_examples.py"
    wb.properties.created = FIXED_TIME
    wb.properties.modified = FIXED_TIME
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    wb.save(buf)
    path.write_bytes(_reproducible_zip(buf.getvalue()))
    return path


def _card_date(d: dt.date) -> str:
    return d.strftime("%d %b %Y").upper()


def _pdf(path: Path, draw: Any) -> Path:
    """Write a reproducible PDF: reportlab's invariant mode fixes the dates and document id."""
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, invariant=1)
    c.setCreator("formpilot examples/make_examples.py")
    c.setProducer("reportlab (invariant)")
    c.setTitle(path.stem)
    draw(c)
    c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())
    return path


def write_pr_card(path: Path, overrides: dict[str, Any] | None = None) -> Path:
    """A fictional permanent resident card (front), as a photocopy on a letter page. Labels above values."""
    v = {**PR_CARD, **(overrides or {})}

    def draw(c: Any) -> None:
        from reportlab.lib.colors import Color

        x, y, w, h = 72, 480, 468, 280
        c.setFillColor(Color(0.93, 0.95, 0.97))
        c.roundRect(x, y, w, h, 14, stroke=0, fill=1)
        c.setStrokeColor(Color(0.55, 0.6, 0.68))
        c.roundRect(x, y, w, h, 14, stroke=1, fill=0)
        c.setFillColor(Color(0.1, 0.2, 0.4))
        c.setFont("Helvetica-Bold", 9)
        c.drawString(x + 18, y + h - 24, "UNITED STATES OF AMERICA")
        c.setFont("Helvetica-Bold", 15)
        c.drawString(x + 18, y + h - 44, "PERMANENT RESIDENT CARD")
        c.setFillColor(Color(0.7, 0.75, 0.82))
        c.rect(x + 18, y + 40, 110, 140, stroke=0, fill=1)  # photo placeholder
        c.setFillColor(Color(0.25, 0.3, 0.38))
        c.setFont("Helvetica", 7)
        c.drawString(x + 44, y + 106, "(no photo)")

        def field(label: str, value: str, fx: float, fy: float) -> None:
            c.setFillColor(Color(0.35, 0.4, 0.48))
            c.setFont("Helvetica", 6.5)
            c.drawString(fx, fy, label)
            c.setFillColor(Color(0.05, 0.08, 0.15))
            c.setFont("Helvetica-Bold", 10)
            c.drawString(fx, fy - 12, value)

        col1, col2, col3 = x + 146, x + 262, x + 338
        field("Surname", v["family_name"], col1, y + 200)
        field("Given Name", v["given_name"], col1, y + 172)
        field("USCIS#", v["a_number"], col1, y + 144)
        field("Category", v["category"], col2, y + 144)
        field("Country of Birth", v["country_of_birth"], col3, y + 144)
        field("Date of Birth", _card_date(v["date_of_birth"]), col1, y + 116)
        field("Sex", v["sex"], col2, y + 116)
        field("Card Expires", _card_date(v["card_expires"]), col1, y + 88)
        field("Resident Since", _card_date(v["resident_since"]), col2, y + 88)
        c.setFillColor(Color(0.75, 0.1, 0.1))
        c.setFont("Helvetica-Bold", 11)
        c.drawString(x + 146, y + 46, "FICTIONAL SPECIMEN - NOT A REAL DOCUMENT")
        c.setFont("Helvetica", 8)
        c.setFillColor(Color(0.3, 0.3, 0.3))
        c.drawString(72, 440, "Generated by FormPilot examples/make_examples.py for demonstration. Every value is "
                     "invented.")

    return _pdf(path, draw)


def write_marriage_certificate(path: Path, before: str = "FICTITIA", after: str = "FICTITIA-NOVAK") -> Path:
    """A fictional marriage certificate: the legal name-change document. Labels and values on one line."""

    def draw(c: Any) -> None:
        c.setFont("Helvetica-Bold", 16)
        c.drawString(72, 720, "CERTIFICATE OF MARRIAGE")
        c.setFont("Helvetica", 9)
        c.drawString(72, 702, "County of Example, State of Illinois (fictional registry)")
        c.setFont("Helvetica", 11)
        rows = [("Bride", "MARIA ELENA FICTITIA"), ("Surname before marriage", before), ("Name after marriage", after),
                ("Spouse", "TOMAS NOVAK"), ("Date of marriage", "14 FEB 2024"), ("Registration no.", "FX-2024-00042")]
        for i, (label, value) in enumerate(rows):
            c.drawString(72, 660 - 24 * i, f"{label}: {value}")
        c.setFont("Helvetica-Bold", 11)
        c.drawString(72, 480, "FICTIONAL SPECIMEN - NOT A REAL DOCUMENT")

    return _pdf(path, draw)


def write_evidence(directory: Path, doc_id: str, doc_type: str, filename: str, description: str,
                   fields: list[tuple[str, Any, str]], page: int = 1) -> Path:
    """Seeded evidence *metadata* (YAML), for documents FormPilot cannot read. Not used by the demo scenarios."""
    directory.mkdir(parents=True, exist_ok=True)
    data = {
        "schema_version": 1,
        "document": {"id": doc_id, "filename": filename, "type": doc_type, "fictional": True,
                     "description": description},
        "extracted_fields": [{"key": k, "value": v, "page": page, "extraction_method": "manually_seeded",
                              "source_location": loc} for k, v, loc in fields],
    }
    out = directory / f"{doc_id.lower()}_{doc_type}.yaml"
    header = ("# FICTIONAL evidence metadata. Values were manually seeded to simulate what an extraction\n"
              "# step would produce; no real document was read. See docs/PROVENANCE_MODEL.md.\n")
    out.write_text(header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return out


def build_all(out: Path) -> None:
    ev = out / "evidence"
    # 1. clean: the PR card agrees with the intake
    write_workbook(out / "intake_exemplar.xlsx")
    write_pr_card(ev / "exemplar" / "permanent_resident_card.pdf")
    # 2. validation errors (no supporting documents)
    write_workbook(out / "intake_with_errors.xlsx", {
        "date_of_birth": dt.date(2035, 1, 1),
        "a_number": "A-12345",
        "physical_same_as_mailing": "No",
        "mailing_zip": "6270",
        "daytime_phone": "555-01",
    })
    # 3. conflict: same clean intake, the card disagrees on A-Number and country of birth
    write_workbook(out / "intake_conflict.xlsx", {"country_of_citizenship": "Spain"})
    write_pr_card(ev / "conflict" / "permanent_resident_card.pdf",
                  {"a_number": "A000123465", "country_of_birth": "SPAIN"})
    # 4. name change: the card shows the prior name; no name-change document provided
    write_workbook(out / "intake_name_change.xlsx", {
        "application_reason": "name_changed", "name_changed": "Yes", "family_name": "Fictitia-Novak",
        "prior_family_name": "Fictitia", "prior_given_name": "Maria", "prior_middle_name": "Elena",
    })
    write_pr_card(ev / "name_change" / "permanent_resident_card.pdf")
    # 5. conditional resident with an expiring 2-year card
    write_workbook(out / "intake_conditional.xlsx", {
        "residence_status": "CONDITIONAL", "application_reason": "expired_or_expiring",
        "class_of_admission": "CR1", "date_of_admission": dt.date(2025, 2, 10),
        "card_expiration_date": dt.date(2027, 2, 10),
    })
    # Loose documents to try the upload with (e.g. intake_name_change.xlsx + both PDFs: the warning goes away)
    write_pr_card(out / "documents" / "permanent_resident_card.pdf")
    write_marriage_certificate(out / "documents" / "marriage_certificate.pdf")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "examples"
    build_all(target)
    print(f"wrote examples to {target}")
