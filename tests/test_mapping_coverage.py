from __future__ import annotations

from pathlib import Path

import yaml
from conftest import AS_OF, workbook

from formpilot.coverage import build_coverage, coverage_text
from formpilot.mapping import load_mapping
from formpilot.models import Category, CoverageClass, GateState
from formpilot.pdf_utils import inspect_pdf
from formpilot.review_package import build_package

MAPPING = ".claude/skills/uscis-i90-fill/mapping/i90_fields.yaml"
FORM = "forms/fixture/i-90-fixture.pdf"


def test_every_discovered_field_is_classified(root: Path) -> None:
    inv = inspect_pdf(root / FORM)
    c = build_coverage(inv, load_mapping(root / MAPPING))
    assert c.total_discovered == len(inv.fields) == 89
    assert c.status == "COMPLETE" and c.counts["unmapped"] == 0
    assert c.counts == {"mapped": 78, "human_only": 6, "unsupported": 1, "not_applicable": 4, "unmapped": 0}
    assert all(e.reason for e in c.entries if e.classification in {CoverageClass.UNSUPPORTED,
                                                                   CoverageClass.NOT_APPLICABLE})
    text = coverage_text(c, "I-90 form mapping coverage")
    assert "Total discovered PDF fields:" in text and "Coverage status: COMPLETE" in text


def _edit_mapping(root_copy: Path, fn) -> None:  # type: ignore[no-untyped-def]
    p = root_copy / MAPPING
    data = yaml.safe_load(p.read_text())
    fn(data)
    p.write_text(yaml.safe_dump(data, sort_keys=False))


def test_unmapped_fields_are_visible(root_copy: Path, examples: Path) -> None:
    _edit_mapping(root_copy, lambda d: d.update(fields=[f for f in d["fields"] if f["id"] != "p3_weight"]))
    p = build_package(root_copy, workbook(examples), None, as_of=AS_OF)
    assert p.body.coverage.status == "REVIEW_REQUIRED"
    [e] = [e for e in p.body.coverage.entries if e.classification is CoverageClass.UNMAPPED]
    assert e.pdf_field == "P3_Line9_Weight"
    assert p.body.gate.state is GateState.REVIEW_REQUIRED


def test_mapping_to_missing_or_wrong_type_field_is_integrity_error(root_copy: Path, examples: Path) -> None:
    def breaks(d):  # type: ignore[no-untyped-def]
        for f in d["fields"]:
            if f["id"] == "p1_family_name":
                f["pdf_field"] = "P1_DoesNotExist"
            if f["id"] == "p1_gender":
                f["options"] = {"Male": "/M", "Female": "/W"}
    _edit_mapping(root_copy, breaks)
    p = build_package(root_copy, workbook(examples), None, as_of=AS_OF)
    assert p.body.coverage.status == "BROKEN"
    integrity = [r for r in p.body.validation if r.category is Category.INTEGRITY]
    assert {r.rule for r in integrity} >= {"mapping_field_exists", "mapping_field_type"}
    assert p.body.gate.state is GateState.BLOCKED and not p.body.gate.forceable


def test_mapping_bound_to_other_edition_is_rejected(root_copy: Path, examples: Path) -> None:
    _edit_mapping(root_copy, lambda d: d.update(form_sha256="0" * 64))
    p = build_package(root_copy, workbook(examples), None, as_of=AS_OF)
    [r] = [r for r in p.body.validation if r.rule == "mapping_edition"]
    assert "built for edition" in r.message and p.body.gate.state is GateState.BLOCKED
