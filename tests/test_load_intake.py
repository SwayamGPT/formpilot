from __future__ import annotations

from pathlib import Path

from conftest import workbook

from formpilot.loaders.xlsx import load_intake, load_intake_schema


def schema(root: Path):  # type: ignore[no-untyped-def]
    return load_intake_schema(root / "schemas" / "intake.schema.yaml")


def test_values_carry_cell_references(root: Path, examples: Path) -> None:
    data = load_intake(workbook(examples), schema(root))
    fam = data.values["family_name"]
    assert (fam.sheet, fam.cell, fam.value) == ("Client", "B4", "Fictitia")
    assert data.values["a_number"].cell == "B2"
    assert data.file_name == "intake_exemplar.xlsx"


def test_types_are_normalized(root: Path, examples: Path) -> None:
    v = load_intake(workbook(examples), schema(root)).values
    assert v["date_of_birth"].value == "1990-01-01"
    assert v["name_changed"].value is False
    assert v["height_feet"].value == 5
    assert v["race"].value == ["White"]
    assert v["ssn"].value is None


def test_parse_errors_are_kept_not_raised(root: Path, examples: Path) -> None:
    import make_examples

    p = make_examples.write_workbook(examples / "bad.xlsx", {"date_of_birth": "31/31/1990", "gender": "Unknown",
                                                              "height_feet": "five"})
    v = load_intake(p, schema(root)).values
    assert v["date_of_birth"].parse_error and v["date_of_birth"].value == "31/31/1990"
    assert "not one of" in (v["gender"].parse_error or "")
    assert v["height_feet"].parse_error


def test_rows_matched_by_key_not_position(root: Path, examples: Path) -> None:
    from openpyxl import load_workbook

    p = workbook(examples)
    wb = load_workbook(p)
    ws = wb["Client"]
    ws.move_range("A2:D2", rows=40)  # move the A-Number row far down
    wb.save(p)
    v = load_intake(p, schema(root)).values["a_number"]
    assert v.cell == "B42" and v.value == "A-000-123-456"
