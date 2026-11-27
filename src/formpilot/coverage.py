"""Classify every field discovered in the PDF. Nothing is silently ignored."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from formpilot.mapping import MappingSpec
from formpilot.models import CoverageClass, CoverageEntry, CoverageReport
from formpilot.pdf_utils import Inventory, PdfField

_KIND_OK: dict[str, Callable[[PdfField], bool]] = {
    "text": lambda f: f.field_type == "/Tx",
    "checkbox": lambda f: f.is_checkbox,
    "radio": lambda f: f.is_radio,
    "choice": lambda f: f.field_type == "/Ch",
    "signature": lambda f: f.field_type in {"/Sig", "/Tx"},
}


def build_coverage(inv: Inventory, mapping: MappingSpec) -> CoverageReport:
    by_field: dict[str, list[str]] = {}
    human_only: dict[str, bool] = {}
    problems: list[str] = []
    for spec in mapping.fields:
        by_field.setdefault(spec.pdf_field, []).append(spec.id)
        human_only[spec.pdf_field] = human_only.get(spec.pdf_field, True) and spec.human_required is not None
        f = inv.fields.get(spec.pdf_field)
        if f is None:
            continue
        if not _KIND_OK[spec.kind](f):
            problems.append(f"{spec.id}: mapped as {spec.kind} but PDF field {spec.pdf_field} is {f.field_type}"
                            f"{' (radio)' if f.is_radio else ''}")
        if f.read_only and spec.human_required is None and not spec.read_only_ok:
            problems.append(f"{spec.id}: PDF field {spec.pdf_field} is read-only (set read_only_ok with a reason "
                            "if XFA scripts unlock it)")
        if spec.kind == "radio" and spec.options:
            bad = sorted(set(spec.options.values()) - set(f.export_values))
            if bad:
                problems.append(f"{spec.id}: export value(s) {bad} not offered by {spec.pdf_field} "
                                f"(has {f.export_values})")
        if spec.kind == "checkbox" and len(f.export_values) != 1:
            problems.append(f"{spec.id}: checkbox {spec.pdf_field} has {len(f.export_values)} on-states")
    problems += [f"duplicate terminal field name in PDF: {n}" for n in inv.duplicate_names if n in by_field]

    unsupported = {d.pdf_field: d.reason for d in mapping.coverage.unsupported}
    not_applicable = {d.pdf_field: d.reason for d in mapping.coverage.not_applicable}
    entries: list[CoverageEntry] = []
    for name, f in sorted(inv.fields.items()):
        if name in by_field:
            cls = CoverageClass.HUMAN_ONLY if human_only[name] else CoverageClass.MAPPED
            reason = None
        elif name in unsupported:
            cls, reason = CoverageClass.UNSUPPORTED, unsupported[name]
        elif name in not_applicable:
            cls, reason = CoverageClass.NOT_APPLICABLE, not_applicable[name]
        else:
            cls, reason = CoverageClass.UNMAPPED, "Present in the PDF but not classified by the mapping"
        entries.append(CoverageEntry(pdf_field=name, field_type=f.field_type, pages=f.pages, widgets=len(f.widgets),
                                     classification=cls, mapping_ids=by_field.get(name, []), reason=reason))
    missing = sorted(n for n in by_field if n not in inv.fields) + \
        sorted(n for n in [*unsupported, *not_applicable] if n not in inv.fields)
    counts = {c.value: sum(1 for e in entries if e.classification is c) for c in CoverageClass}
    status: Literal["COMPLETE", "REVIEW_REQUIRED", "BROKEN"] = "COMPLETE"
    if missing or problems:
        status = "BROKEN"
    elif counts["unmapped"]:
        status = "REVIEW_REQUIRED"
    return CoverageReport(total_discovered=len(entries), counts=counts, status=status, entries=entries,
                          mapped_but_missing_in_pdf=missing, type_mismatches=problems)


def coverage_text(c: CoverageReport, title: str) -> str:
    w = 34
    lines = [title.upper(), "",
             f"{'Total discovered PDF fields:':<{w}}{c.total_discovered:>5}",
             f"{'Mapped fields:':<{w}}{c.counts['mapped']:>5}",
             f"{'Human-only fields:':<{w}}{c.counts['human_only']:>5}",
             f"{'Intentionally unsupported:':<{w}}{c.counts['unsupported']:>5}",
             f"{'Not applicable:':<{w}}{c.counts['not_applicable']:>5}",
             f"{'Unmapped fields:':<{w}}{c.counts['unmapped']:>5}", "",
             f"Coverage status: {c.status.replace('_', ' ')}"]
    for m in c.mapped_but_missing_in_pdf:
        lines.append(f"  MISSING IN PDF: {m}")
    for p in c.type_mismatches:
        lines.append(f"  MISMATCH: {p}")
    for e in c.entries:
        if e.classification is not CoverageClass.MAPPED:
            lines.append(f"  [{e.classification.value}] {e.pdf_field}: {e.reason or ''}".rstrip(": "))
    return "\n".join(lines) + "\n"
