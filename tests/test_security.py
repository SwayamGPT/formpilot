from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import pytest
from conftest import AS_OF, evidence, workbook
from openpyxl import load_workbook

from formpilot.errors import FormPilotError
from formpilot.loaders.evidence import load_evidence
from formpilot.loaders.xlsx import load_intake, load_intake_schema


@pytest.fixture
def schema(root: Path):  # type: ignore[no-untyped-def]
    return load_intake_schema(root / "schemas" / "intake.schema.yaml")


def _code(fn) -> str:  # type: ignore[no-untyped-def]
    with pytest.raises(FormPilotError) as ei:
        fn()
    return ei.value.code


def test_rejects_xlsm_extension(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    p = examples / "macro.xlsm"
    shutil.copy(workbook(examples), p)
    assert _code(lambda: load_intake(p, schema)) == "INPUT_REJECTED"


def test_rejects_macro_part_even_with_xlsx_name(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    p = examples / "sneaky.xlsx"
    with zipfile.ZipFile(workbook(examples)) as src, zipfile.ZipFile(p, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        dst.writestr("xl/vbaProject.bin", b"\x00fake")
    assert _code(lambda: load_intake(p, schema)) == "MACRO_CONTENT_REJECTED"


def test_rejects_non_zip(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    p = examples / "text.xlsx"
    p.write_text("not a workbook")
    assert _code(lambda: load_intake(p, schema)) == "INPUT_REJECTED"


def test_rejects_formula_in_value_cell(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    p = workbook(examples)
    wb = load_workbook(p)
    wb["Client"]["B4"] = '=HYPERLINK("http://example.com","x")'
    wb.save(p)
    with pytest.raises(FormPilotError) as ei:
        load_intake(p, schema)
    assert ei.value.code == "FORMULA_NOT_ALLOWED" and "Client!B4" in ei.value.message


def test_rejects_oversize_and_too_many_sheets(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    p = workbook(examples)
    wb = load_workbook(p)
    for i in range(12):
        wb.create_sheet(f"Extra{i}")
    wb.save(p)
    assert _code(lambda: load_intake(p, schema)) == "INPUT_REJECTED"
    big = examples / "big.xlsx"
    big.write_bytes(b"PK" + b"\0" * 2_100_000)
    assert _code(lambda: load_intake(big, schema)) == "INPUT_TOO_LARGE"


def test_rejects_unknown_and_duplicate_keys(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    p = workbook(examples)
    wb = load_workbook(p)
    wb["Client"]["D30"] = "favourite_colour"
    wb.save(p)
    assert _code(lambda: load_intake(p, schema)) == "UNKNOWN_INTAKE_KEY"
    wb = load_workbook(p)
    wb["Client"]["D30"] = "family_name"
    wb.save(p)
    assert _code(lambda: load_intake(p, schema)) == "DUPLICATE_INTAKE_KEY"


def test_missing_required_sheet(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    p = workbook(examples)
    wb = load_workbook(p)
    del wb["Card"]
    wb.save(p)
    assert _code(lambda: load_intake(p, schema)) == "INTAKE_STRUCTURE"


def test_evidence_filename_traversal_rejected(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    d = evidence(examples, "exemplar")
    f = next(d.glob("*.yaml"))
    f.write_text(f.read_text().replace("filename: fictional_pr_card.pdf", "filename: ../../etc/passwd"))
    assert _code(lambda: load_evidence(d, schema.specs())) == "EVIDENCE_SCHEMA"


def test_evidence_requires_fictional_flag_and_safe_yaml(schema, examples: Path) -> None:  # type: ignore[no-untyped-def]
    d = evidence(examples, "exemplar")
    f = next(d.glob("*.yaml"))
    original = f.read_text()
    f.write_text(original.replace("fictional: true", "fictional: false"))
    assert _code(lambda: load_evidence(d, schema.specs())) == "EVIDENCE_SCHEMA"
    f.write_text("!!python/object/apply:os.system ['echo pwned']\n")
    import yaml

    with pytest.raises(yaml.YAMLError):
        load_evidence(d, schema.specs())


def test_evidence_symlink_rejected(schema, examples: Path, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    d = evidence(examples, "exemplar")
    outside = tmp_path / "outside.yaml"
    shutil.copy(next(d.glob("*.yaml")), outside)
    (d / "link.yaml").symlink_to(outside)
    assert _code(lambda: load_evidence(d, schema.specs())) == "INPUT_REJECTED"


def test_html_is_autoescaped(root: Path, examples: Path, out: Path) -> None:
    import make_examples

    from formpilot.pipeline import review

    p = make_examples.write_workbook(examples / "xss.xlsx", {"mailing_city": "<script>alert(1)</script>"})
    path, _ = review(p, None, out, as_of=AS_OF, show_pii=True)
    html = (path / "report.html").read_text()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
