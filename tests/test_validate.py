from __future__ import annotations

import datetime as dt
from pathlib import Path

import make_examples
from conftest import AS_OF, evidence, workbook

from formpilot.models import Category, GateState, ReviewPackage, Severity, ValidationResult
from formpilot.review_package import build_package


def pkg(root: Path, intake: Path, ev: Path | None = None) -> ReviewPackage:
    return build_package(root, intake, ev, as_of=AS_OF)


def errors(p: ReviewPackage, rule: str | None = None) -> list[ValidationResult]:
    return [r for r in p.body.validation if r.status is Severity.ERROR and (rule is None or r.rule == rule)]


def with_overrides(examples: Path, **kw: object) -> Path:
    return make_examples.write_workbook(examples / "case.xlsx", kw)


def test_clean_exemplar_is_ready(root: Path, examples: Path) -> None:
    p = pkg(root, workbook(examples), evidence(examples, "exemplar"))
    assert p.body.gate.state is GateState.READY_FOR_REVIEW
    assert not errors(p) and p.body.gate.counts["warnings"] == 0


def test_invalid_a_number(root: Path, examples: Path) -> None:
    p = pkg(root, with_overrides(examples, a_number="A-12345"))
    [r] = errors(p, "a_number")
    assert r.category is Category.STRUCTURAL and r.source_ref == "Client!B2"
    assert r.actual_value is not None and "12345" not in r.actual_value  # redacted
    assert p.body.gate.state is GateState.BLOCKED


def test_future_date_of_birth(root: Path, examples: Path) -> None:
    p = pkg(root, with_overrides(examples, date_of_birth=dt.date(2035, 1, 1)))
    [r] = errors(p, "date_of_birth")
    assert r.category is Category.SEMANTIC and r.message == "Date of birth is in the future"
    assert r.source_ref == "Client!B12"


def test_missing_physical_address_is_cross_field_error(root: Path, examples: Path) -> None:
    p = pkg(root, with_overrides(examples, physical_same_as_mailing="No"))
    rs = errors(p, "physical_address_when_different")
    assert {r.keys[0] for r in rs} == {"physical_street", "physical_city", "physical_state", "physical_zip"}
    assert all(r.category is Category.CROSS_FIELD for r in rs)
    assert p.body.gate.counts["missing"] == 4


def test_conditional_resident_rules_depend_on_reason(root: Path, examples: Path) -> None:
    expiring = pkg(root, workbook(examples, "conditional"))
    [r] = errors(expiring, "conditional_resident_reason")
    assert r.category is Category.ELIGIBILITY and "I-751" in r.message and "attorney review" in r.message
    assert expiring.body.gate.state is GateState.BLOCKED and not expiring.body.gate.forceable

    # A conditional resident whose card was LOST may use Form I-90: no eligibility flag.
    lost = pkg(root, with_overrides(examples, residence_status="CONDITIONAL", application_reason="lost_stolen_destroyed",
                                    class_of_admission="CR1", date_of_admission=dt.date(2025, 2, 10)))
    assert not [r for r in lost.body.validation if r.category is Category.ELIGIBILITY]
    assert lost.body.gate.state is GateState.READY_FOR_REVIEW
    checked = {rec.pdf_field for rec in lost.body.records if rec.kind == "checkbox" and rec.value is True}
    assert "P2_Line2b1_LostStolen" in checked and "P2_Line2a1_LostStolen" not in checked


def test_turned_14_under_age_is_error(root: Path, examples: Path) -> None:
    p = pkg(root, with_overrides(examples, application_reason="turned_14", date_of_birth=dt.date(2014, 1, 1)))
    assert errors(p, "turned_14_age")


def test_conflicts_and_swap_detected(root: Path, examples: Path) -> None:
    p = pkg(root, workbook(examples, "conflict"), evidence(examples, "conflict"))
    rules = {r.rule for r in errors(p)}
    assert rules == {"source_conflicts", "birth_citizenship_swap"}
    assert all(r.category is Category.SOURCE_CONSISTENCY for r in errors(p))
    assert p.body.gate.state is GateState.BLOCKED and not p.body.gate.forceable


def test_name_change_without_document_needs_review(root: Path, examples: Path) -> None:
    p = pkg(root, workbook(examples, "name_change"), evidence(examples, "name_change"))
    assert p.body.gate.state is GateState.REVIEW_REQUIRED
    [w] = [r for r in p.body.validation if r.status is Severity.WARNING]
    assert w.rule == "name_change_evidence"
    flagged = [r.id for r in p.body.records if r.review.required]
    assert flagged == ["p2_a5"]  # only the checked reason box, not every Part 2 checkbox


def test_every_issue_is_actionable(root: Path, examples: Path) -> None:
    p = pkg(root, workbook(examples, "with_errors"))
    for r in p.body.validation:
        if r.status is not Severity.PASSED:
            assert r.action, r
            assert r.source_ref, r
