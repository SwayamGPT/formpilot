"""Generate the fictional demo inputs (reproducibly).

ALL PEOPLE AND DATA HERE ARE FICTIONAL. Phone numbers use the reserved 555-01xx range and
email addresses use example.com. Evidence files are *seeded metadata*, not real documents.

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
import sys
from pathlib import Path
from typing import Any

import yaml
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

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

PR_CARD_FIELDS = [
    ("a_number", "A000123456", "USCIS# line, card front"),
    ("family_name", "Fictitia", "Surname line, card front"),
    ("given_name", "Maria", "Given name line, card front"),
    ("date_of_birth", "1990-01-01", "Date of birth, card front"),
    ("country_of_birth", "Portugal", "Country of birth, card front"),
    ("class_of_admission", "IR1", "Category, card front"),
]


def _schema() -> dict[str, Any]:
    with (ROOT / "schemas" / "intake.schema.yaml").open(encoding="utf-8") as fh:
        data: dict[str, Any] = yaml.safe_load(fh)
    return data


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
    wb.save(path)
    return path


def write_evidence(directory: Path, doc_id: str, doc_type: str, filename: str, description: str,
                   fields: list[tuple[str, Any, str]], page: int = 1) -> Path:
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
    # 1. clean
    write_workbook(out / "intake_exemplar.xlsx")
    write_evidence(ev / "exemplar", "DOC-001", "permanent_resident_card", "fictional_pr_card.pdf",
                   "Photocopy of the (now lost) permanent resident card, front", PR_CARD_FIELDS)
    # 2. validation errors (no evidence dir)
    write_workbook(out / "intake_with_errors.xlsx", {
        "date_of_birth": dt.date(2035, 1, 1),
        "a_number": "A-12345",
        "physical_same_as_mailing": "No",
        "mailing_zip": "6270",
        "daytime_phone": "555-01",
    })
    # 3. conflict: same clean intake, evidence disagrees on A-Number and country of birth
    conflict_fields = [(k, v, loc) for k, v, loc in PR_CARD_FIELDS if k not in {"a_number", "country_of_birth"}]
    conflict_fields += [("a_number", "A000123465", "USCIS# line, card front"),
                        ("country_of_birth", "Spain", "Country of birth, card front")]
    write_workbook(out / "intake_conflict.xlsx", {"country_of_citizenship": "Spain"})
    write_evidence(ev / "conflict", "DOC-001", "permanent_resident_card", "fictional_pr_card.pdf",
                   "Photocopy of the permanent resident card, front", conflict_fields)
    # 4. name change: card shows the prior name; no name-change document provided
    write_workbook(out / "intake_name_change.xlsx", {
        "application_reason": "name_changed", "name_changed": "Yes", "family_name": "Fictitia-Novak",
        "prior_family_name": "Fictitia", "prior_given_name": "Maria", "prior_middle_name": "Elena",
    })
    write_evidence(ev / "name_change", "DOC-001", "permanent_resident_card", "fictional_pr_card.pdf",
                   "Current permanent resident card, front (issued before the name change)", PR_CARD_FIELDS)
    # 5. conditional resident with an expiring 2-year card
    write_workbook(out / "intake_conditional.xlsx", {
        "residence_status": "CONDITIONAL", "application_reason": "expired_or_expiring",
        "class_of_admission": "CR1", "date_of_admission": dt.date(2025, 2, 10),
        "card_expiration_date": dt.date(2027, 2, 10),
    })


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "examples"
    build_all(target)
    print(f"wrote examples to {target}")
