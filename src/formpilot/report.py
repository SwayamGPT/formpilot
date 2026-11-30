"""HTML review dashboard (Jinja2 with autoescaping ON; values are never marked safe)."""

from __future__ import annotations

from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from formpilot import DISCLAIMER
from formpilot.config import find_root
from formpilot.models import (
    ApprovalManifest,
    FieldRecord,
    ProvenanceState,
    ReviewPackage,
    Scalar,
    Severity,
)
from formpilot.pdf_utils import Inventory
from formpilot.redact import mask

PART_TITLES = {
    1: "Part 1. Information About You",
    2: "Part 2. Application Type",
    3: "Part 3. Processing Information",
    4: "Part 4. Accommodations",
    5: "Part 5. Applicant's Statement, Contact Information, Signature",
    6: "Part 6. Interpreter",
    7: "Part 7. Preparer",
    8: "Part 8. Additional Information",
}

STATE_HELP = {
    "direct": "Copied directly from the intake",
    "transformed": "Formatted or normalized from the source value",
    "derived": "Computed from other values by a documented rule",
    "constant": "Fixed value from an approved rule",
    "missing": "Required information unavailable",
    "conflict": "Sources disagree; not resolved",
    "not_applicable": "Field genuinely does not apply",
    "human_required": "A human must supply or attest",
}


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(find_root() / "templates")),
                      autoescape=select_autoescape(default=True, default_for_string=True),
                      undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    return env


def _show(value: Scalar, sensitive: bool, show_pii: bool) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    s = ", ".join(value) if isinstance(value, list) else str(value)
    return mask(s) if sensitive and not show_pii else s


def _row(rec: FieldRecord, sensitive_keys: frozenset[str], show_pii: bool, inv: Inventory) -> dict[str, Any]:
    sens = rec.kind == "text" and bool(set(rec.keys) & sensitive_keys)
    status = rec.validation.status
    if rec.state in {ProvenanceState.MISSING, ProvenanceState.CONFLICT}:
        status = "error"
    chip = {"error": "error", "warning": "warning", "passed": "passed"}.get(status, "info")
    if rec.state is ProvenanceState.HUMAN_REQUIRED:
        chip = "human"
    if rec.state is ProvenanceState.NOT_APPLICABLE:
        chip = "muted"
    f = inv.fields.get(rec.pdf_field)
    return {
        "id": rec.id, "part": rec.part, "form_item": rec.form_item, "label": rec.label, "kind": rec.kind, "page": rec.page,
        "value": rec.display_value if rec.kind != "text" else _show(rec.value, sens, show_pii),
        "masked": sens and not show_pii and rec.value not in (None, ""),
        "state": rec.state.value, "state_help": STATE_HELP[rec.state.value], "chip": chip,
        "status": status, "reason": rec.reason, "derivation": rec.derivation,
        "refs": [s.ref for s in rec.source_refs],
        "sources": [{"ref": s.ref, "kind": s.kind, "document": s.document, "label": s.label or "",
                     "location": s.location or "", "reliability": s.reliability.replace("_", " ")}
                    for s in rec.source_refs],
        "transformation": None if rec.transformation is None else {
            "type": rec.transformation.type,
            "original": _show(rec.transformation.original, sens, show_pii),
            "applied": _show(rec.transformation.applied, sens, show_pii)},
        "confidence": None if rec.confidence is None else {
            "method": rec.confidence.method.replace("_", " "), "reason": rec.confidence.reason},
        "rules": rec.validation.rules,
        "results": [{"rule": r.rule, "category": r.category.value.replace("_", " "), "status": r.status.value,
                     "message": r.message, "ref": r.source_ref or ""} for r in rec.validation.results],
        "review": rec.review.model_dump(),
        "pdf_field": rec.pdf_field,
        "widgets": [{"page": w.page, "rect": w.rect} for w in f.widgets] if f else [],
    }


def _evidence_trace(pkg: ReviewPackage, sensitive: frozenset[str], show_pii: bool) -> list[dict[str, Any]]:
    out = []
    profile = pkg.body.profile
    for doc in profile.documents:
        rows = []
        for key, fv in sorted(profile.values.items()):
            ev_refs = [s for s in [*fv.sources, *fv.corroborated_by] if s.doc_id == doc.id]
            conflict_vals = [cv for cv in (fv.conflict.values if fv.conflict else []) if cv.source.doc_id == doc.id]
            for ref in ev_refs + [cv.source for cv in conflict_vals]:
                value = next((cv.value for cv in conflict_vals if cv.source == ref), fv.value)
                intake_ref = next((s.ref for s in fv.sources if s.kind == "intake"), None) or \
                    next((cv.source.ref for cv in (fv.conflict.values if fv.conflict else [])
                          if cv.source.kind == "intake"), None)
                if conflict_vals:
                    status = "conflict"
                elif ref in fv.corroborated_by:
                    status = "matches intake"
                else:
                    status = "value taken from evidence"
                dests = [r.form_item for r in pkg.body.records if key in r.keys and
                         r.state not in {ProvenanceState.NOT_APPLICABLE}]
                rows.append({"key": key, "value": _show(value, key in sensitive, show_pii),
                             "location": f"p.{ref.page} · {ref.location or ''}", "intake_ref": intake_ref or "—",
                             "status": status, "destinations": sorted(set(dests)), "ref": ref.ref,
                             "page": ref.page, "bbox": ref.bbox,
                             "snippet": snippet_name(doc.id, key) if ref.bbox else None})
        notes = [{"message": n.message, "action": n.action} for n in profile.extraction_notes if n.doc_id == doc.id]
        out.append({"id": doc.id, "filename": doc.filename, "type": doc.type.replace("_", " "),
                    "description": doc.description, "extraction": doc.extraction, "pages": doc.pages,
                    "rows": rows, "notes": notes})
    return out


def snippet_name(doc_id: str, key: str) -> str:
    return f"evidence/{doc_id}-{key}.png"


def ui_views(pkg: ReviewPackage, inventory: Inventory, sensitive: frozenset[str],
             show_pii: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """What the dashboard shows, masked exactly like the report: (fields view, extraction view)."""
    rows = [_row(r, sensitive, show_pii, inventory) for r in pkg.body.records]
    keep = ("id", "part", "form_item", "label", "kind", "value", "masked", "state", "chip", "status", "reason",
            "derivation", "refs", "sources", "pdf_field")
    fields = {
        "package_id": pkg.package_id,
        "filled": [{k: r[k] for k in keep} for r in rows if r["state"] not in {"missing", "conflict", "not_applicable",
                                                                               "human_required"}
                   and r["value"] not in (None, "", "No", "Off", "unchecked")],
        "missing": [{k: r[k] for k in keep} for r in rows if r["state"] in {"missing", "conflict"}],
        "for_a_person": [{k: r[k] for k in keep} for r in rows if r["state"] == "human_required"],
        "coverage": {"total": pkg.body.coverage.total_discovered, **pkg.body.coverage.counts},
    }
    extraction = {"package_id": pkg.package_id, "documents": _evidence_trace(pkg, sensitive, show_pii)}
    return fields, extraction


def render_report(pkg: ReviewPackage, *, stage: str, inventory: Inventory, page_count: int, show_pii: bool,
                  sensitive: frozenset[str], approval: ApprovalManifest | None = None,
                  verification: dict[str, Any] | None = None, repro: list[dict[str, str]] | None = None,
                  pages_filled: bool = False) -> str:
    rows = [_row(r, sensitive, show_pii, inventory) for r in pkg.body.records]
    parts = [{"n": n, "title": PART_TITLES.get(n, f"Part {n}"), "rows": [r for r in rows if r["part"] == n]}
             for n in sorted({r["part"] for r in rows})]
    issues = sorted((r for r in pkg.body.validation if r.status is not Severity.PASSED),
                    key=lambda r: (r.status is not Severity.ERROR, r.source_ref or "~"))
    g = pkg.body.gate
    counts = g.counts
    tiles = [
        ("Mapped fields", counts["fields"], "neutral"),
        ("Passed all rules", counts["passed"], "passed"),
        ("Warnings", counts["warnings"], "warning" if counts["warnings"] else "neutral"),
        ("Errors", counts["errors"], "error" if counts["errors"] else "neutral"),
        ("Missing", counts["missing"], "error" if counts["missing"] else "neutral"),
        ("Conflicts", counts["conflicts"], "error" if counts["conflicts"] else "neutral"),
        ("Need review", counts["review_required"], "warning" if counts["review_required"] else "neutral"),
        ("Human-required", counts["human_required"], "human"),
    ]
    page_sizes = inventory.page_sizes
    return _env().get_template("report.html.j2").render(
        stage=stage, pkg=pkg, gate=g, tiles=tiles, parts=parts, issues=issues,
        coverage=pkg.body.coverage, evidence=_evidence_trace(pkg, sensitive, show_pii),
        pages=[{"n": i, "src": f"pages/page-{i}.png", "w": page_sizes[i][0], "h": page_sizes[i][1]}
               for i in range(1, page_count + 1)],
        rows=rows, show_pii=show_pii, approval=approval, verification=verification, repro=repro or [],
        pages_filled=pages_filled, disclaimer=DISCLAIMER, official=pkg.body.form.official,
        state_help=STATE_HELP)

