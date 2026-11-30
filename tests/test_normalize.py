from __future__ import annotations

from pathlib import Path

from conftest import evidence, workbook

from formpilot.loaders.evidence import load_evidence
from formpilot.loaders.xlsx import load_intake, load_intake_schema
from formpilot.models import ClientProfile
from formpilot.normalize import build_profile


def profile(root: Path, intake: Path, ev: Path | None) -> ClientProfile:
    schema = load_intake_schema(root / "schemas" / "intake.schema.yaml")
    return build_profile(load_intake(intake, schema), load_evidence(ev, schema.specs()), schema.specs())


def test_evidence_corroborates_matching_values(root: Path, examples: Path) -> None:
    p = profile(root, workbook(examples), evidence(examples, "exemplar"))
    a = p.get("a_number")
    assert a is not None and a.conflict is None
    assert a.sources[0].ref == "Client!B2"
    # 'A-000-123-456' and 'A000123456' are the same number
    assert [s.ref for s in a.corroborated_by] == ["DOC-001 p.1"]


def test_conflicts_are_recorded_not_resolved(root: Path, examples: Path) -> None:
    p = profile(root, workbook(examples, "conflict"), evidence(examples, "conflict"))
    a = p.get("a_number")
    assert a is not None and a.conflict is not None
    assert {cv.source.ref for cv in a.conflict.values} == {"Client!B2", "DOC-001 p.1"}
    assert p.val("a_number") is None  # nobody may read a "winning" value


def test_pr_card_name_matches_prior_name_after_name_change(root: Path, examples: Path) -> None:
    p = profile(root, workbook(examples, "name_change"), evidence(examples, "name_change"))
    fam, prior = p.get("family_name"), p.get("prior_family_name")
    assert fam is not None and prior is not None
    assert fam.conflict is None and not fam.corroborated_by  # current name is not on the old card
    assert [s.ref for s in prior.corroborated_by] == ["DOC-001 p.1"]


def test_blank_intake_value_filled_from_evidence_keeps_both_refs(root: Path, examples: Path) -> None:
    import make_examples

    wb = make_examples.write_workbook(examples / "blank_coa.xlsx", {"class_of_admission": None})
    p = profile(root, wb, evidence(examples, "exemplar"))
    coa = p.get("class_of_admission")
    assert coa is not None and coa.value == "IR1"
    assert [s.kind for s in coa.sources] == ["evidence", "intake"]
    assert coa.sources[0].reliability == "document_extracted" and coa.sources[0].bbox is not None
    assert coa.confidence.method == "extraction_engine"  # read from the PDF, still not a probability
