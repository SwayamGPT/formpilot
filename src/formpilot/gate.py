"""Attach validation results to records and decide the review gate."""

from __future__ import annotations

from formpilot.mapping import MappingSpec
from formpilot.models import (
    Category,
    CoverageReport,
    FieldRecord,
    GateDecision,
    GateState,
    ProvenanceState,
    Severity,
    ValidationResult,
)
from formpilot.pdf_utils import Inventory

_RANK = {"not_run": 0, "passed": 1, "warning": 2, "error": 3}


def attach_results(records: list[FieldRecord], results: list[ValidationResult], mapping: MappingSpec) -> None:
    review_flags = {s.id: s.review for s in mapping.fields if s.review}
    for rec in records:
        # A not-applicable field, or a derived checkbox left unchecked, is not what a result about its
        # driving keys is *about*; attaching it there would only bury the real finding.
        if rec.state is ProvenanceState.NOT_APPLICABLE or (
                rec.state is ProvenanceState.DERIVED and rec.value is not True):
            mine = [r for r in results if r.category is Category.SOURCE_CONSISTENCY and set(r.keys) & set(rec.keys)]
        else:
            mine = [r for r in results if set(r.keys) & set(rec.keys)]
        rec.validation.results = mine
        rec.validation.rules = sorted({r.rule for r in mine})
        status = "not_run"
        for r in mine:
            if _RANK[r.status.value] > _RANK[status]:
                status = r.status.value
        rec.validation.status = status  # type: ignore[assignment]
        reasons = []
        if status == "warning":
            reasons.append("validation warning")
        if rec.id in review_flags and rec.writes_value:
            reasons.append(str(review_flags[rec.id]))
        if rec.state is ProvenanceState.CONFLICT:
            reasons.append("unresolved source conflict")
        if reasons:
            rec.review.required = True
            rec.review.status = "pending"
            rec.review.reason = "; ".join(reasons)


def fit_results(records: list[FieldRecord], inv: Inventory) -> list[ValidationResult]:
    """A value longer than the PDF field's /MaxLen would be silently truncated by viewers."""
    out = []
    for rec in records:
        f = inv.fields.get(rec.pdf_field)
        if f is None or f.max_len is None or not rec.writes_value or rec.kind not in {"text", "choice"}:
            continue
        n = len(str(rec.value))
        if n > f.max_len:
            out.append(ValidationResult(
                rule="fits_form_field", category=Category.STRUCTURAL, status=Severity.ERROR,
                message=f"{rec.form_item} ({rec.label}) has {n} characters but the form field holds {f.max_len}",
                keys=rec.keys, source_ref=rec.source_refs[0].ref if rec.source_refs else None,
                source_refs=[r.ref for r in rec.source_refs], expected=f"At most {f.max_len} characters",
                action="Abbreviate (e.g. USPS street abbreviations) or continue the answer in Part 8"))
    return out


def integrity_results(coverage: CoverageReport, unknown_rules: list[str], edition_ok: bool,
                      edition_msg: str) -> list[ValidationResult]:
    out = []
    if not edition_ok:
        out.append(ValidationResult(rule="mapping_edition", category=Category.INTEGRITY, status=Severity.ERROR,
                                    message=edition_msg, action="Rebuild the mapping for this form edition"))
    for m in coverage.mapped_but_missing_in_pdf:
        out.append(ValidationResult(rule="mapping_field_exists", category=Category.INTEGRITY, status=Severity.ERROR,
                                    message=f"Mapped PDF field {m} does not exist in the form",
                                    action="Fix the mapping (run formpilot inspect on the form)"))
    for p in coverage.type_mismatches:
        out.append(ValidationResult(rule="mapping_field_type", category=Category.INTEGRITY, status=Severity.ERROR,
                                    message=p, action="Fix the mapping"))
    for name in unknown_rules:
        out.append(ValidationResult(rule="unknown_validator", category=Category.INTEGRITY, status=Severity.ERROR,
                                    message=f"Mapping references unknown validator {name!r}", action="Fix the mapping"))
    if coverage.counts.get("unmapped"):
        out.append(ValidationResult(rule="coverage_unmapped", category=Category.INTEGRITY, status=Severity.WARNING,
                                    message=f"{coverage.counts['unmapped']} PDF field(s) are not classified by the "
                                    "mapping", action="Classify every field (mapped, human-only, unsupported, "
                                    "not applicable)"))
    return out


def decide(records: list[FieldRecord], results: list[ValidationResult]) -> GateDecision:
    errors = [r for r in results if r.status is Severity.ERROR]
    warnings = [r for r in results if r.status is Severity.WARNING]
    counts = {
        "fields": len(records),
        "errors": len(errors),
        "warnings": len(warnings),
        "missing": sum(r.state is ProvenanceState.MISSING for r in records),
        "conflicts": sum(r.state is ProvenanceState.CONFLICT for r in records),
        "human_required": sum(r.state is ProvenanceState.HUMAN_REQUIRED for r in records),
        "review_required": sum(r.review.required for r in records),
        "passed": sum(r.validation.status == "passed" for r in records),
    }
    if errors or counts["missing"] or counts["conflicts"]:
        reasons = [f"{e.category.value}: {e.message}" for e in errors]
        if counts["conflicts"] and not any(e.category is Category.SOURCE_CONSISTENCY for e in errors):
            reasons.append("unresolved source conflicts")
        return GateDecision(state=GateState.BLOCKED, reasons=reasons, counts=counts,
                            blocking_rules=sorted({e.rule for e in errors}),
                            forceable=bool(errors) and all(e.forceable for e in errors) and not counts["conflicts"])
    if warnings or counts["review_required"]:
        reasons = [f"{w.category.value}: {w.message}" for w in warnings]
        reasons += [f"{r.form_item}: {r.review.reason}" for r in records if r.review.required and r.review.reason
                    and "validation warning" not in r.review.reason]
        return GateDecision(state=GateState.REVIEW_REQUIRED, reasons=reasons, counts=counts)
    return GateDecision(state=GateState.READY_FOR_REVIEW,
                        reasons=["All required fields present, every value traced to a source, no warnings"],
                        counts=counts)
