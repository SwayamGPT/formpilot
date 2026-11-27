from __future__ import annotations

from pathlib import Path

import pytest
from conftest import AS_OF, evidence, workbook

from formpilot.models import ProvenanceState
from formpilot.review_package import build_package

NO_SOURCE_STATES = {ProvenanceState.MISSING, ProvenanceState.NOT_APPLICABLE, ProvenanceState.CONSTANT,
                    ProvenanceState.HUMAN_REQUIRED}
SCENARIOS = [("exemplar", "exemplar"), ("with_errors", None), ("conflict", "conflict"),
             ("name_change", "name_change"), ("conditional", None)]


@pytest.mark.parametrize(("name", "ev"), SCENARIOS)
def test_every_output_field_has_provenance(root: Path, examples: Path, name: str, ev: str | None) -> None:
    p = build_package(root, workbook(examples, name), evidence(examples, ev) if ev else None, as_of=AS_OF)
    mapped = {s.pdf_field for s in __import__("formpilot.mapping", fromlist=["x"]).load_mapping(
        root / ".claude/skills/uscis-i90-fill/mapping/i90_fields.yaml").fields}
    assert {r.pdf_field for r in p.body.records} == mapped  # nothing silently omitted
    for r in p.body.records:
        assert r.pdf_field and r.form_item
        if r.state in NO_SOURCE_STATES or r.state is ProvenanceState.CONFLICT:
            assert r.reason, f"{r.id} is {r.state} without a documented reason"
        else:
            assert r.source_refs, f"{r.id} has a value but no source"
            assert r.transformation is not None or r.derivation, r.id
        if r.state is ProvenanceState.DERIVED:
            assert r.derivation and all(ref.ref in r.derivation for ref in r.source_refs)
        if r.state is ProvenanceState.CONSTANT:
            assert r.source_refs[0].kind == "rule" and r.source_refs[0].reliability == "approved_rule"


def test_human_required_fields_never_carry_values(root: Path, examples: Path) -> None:
    p = build_package(root, workbook(examples), evidence(examples, "exemplar"), as_of=AS_OF)
    human = [r for r in p.body.records if r.state is ProvenanceState.HUMAN_REQUIRED]
    assert {r.id for r in human} == {"p5_signature", "p5_signature_date"}
    assert all(r.value is None and not r.writes_value for r in human)


def test_conflict_records_write_nothing(root: Path, examples: Path) -> None:
    p = build_package(root, workbook(examples, "conflict"), evidence(examples, "conflict"), as_of=AS_OF)
    conflicted = [r for r in p.body.records if r.state is ProvenanceState.CONFLICT]
    assert {r.id for r in conflicted} == {"p1_a_number", "hdr_a_number", "p1_country_birth"}
    assert all(not r.writes_value and len(r.source_refs) == 2 for r in conflicted)


def test_transformations_record_original_and_applied(root: Path, examples: Path) -> None:
    p = build_package(root, workbook(examples), evidence(examples, "exemplar"), as_of=AS_OF)
    rec = {r.id: r for r in p.body.records}
    dob = rec["p1_dob"]
    assert dob.state is ProvenanceState.TRANSFORMED and dob.transformation is not None
    assert (dob.transformation.original, dob.transformation.applied) == ("1990-01-01", "01/01/1990")
    fam = rec["p1_family_name"]
    assert fam.state is ProvenanceState.DIRECT and fam.transformation is not None
    assert fam.transformation.type == "direct_mapping"
    assert [s.ref for s in fam.source_refs] == ["Client!B4", "DOC-001 p.1"]  # intake + corroborating evidence
    assert fam.confidence is not None and fam.confidence.value is None  # not scored, never "truth"
