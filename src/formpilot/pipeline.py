"""High-level operations used by the CLI and the Claude skill: review, approve, fill."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any, cast

from pypdf import PdfReader
from pypdf.generic import DictionaryObject

from formpilot import DISCLAIMER
from formpilot.approval import check_approval_file, create_approval, verify_against
from formpilot.config import find_root
from formpilot.coverage import coverage_text
from formpilot.environment import compare, fingerprint
from formpilot.errors import FormPilotError
from formpilot.integrity import sha256_file, sha256_json
from formpilot.models import ApprovalManifest, ProvenanceState, ReviewPackage, Severity
from formpilot.pdf_utils import FillInfo, fill_pdf, pdf_values, resolve_checkbox_exports
from formpilot.progress import Progress, noop, stage
from formpilot.publish import Bundle, verify_bundle, write_failure
from formpilot.render import POPPLER_HELP, Renderer, available_renderers, render_pdfium, to_png
from formpilot.report import render_report, ui_views
from formpilot.review_package import build_package, resolve
from formpilot.snippets import render_snippet
from formpilot.verify_pdf import verify


def validation_summary(pkg: ReviewPackage) -> dict[str, Any]:
    by_sheet: dict[str, list[dict[str, Any]]] = {}
    for r in pkg.body.validation:
        if r.status is Severity.PASSED:
            continue
        sheet = r.source_ref.split("!")[0] if r.source_ref and "!" in r.source_ref else \
            ("evidence" if r.source_ref else "general")
        by_sheet.setdefault(sheet, []).append({
            "status": r.status.value, "category": r.category.value, "rule": r.rule, "cell": r.source_ref,
            "all_refs": r.source_refs, "message": r.message, "expected": r.expected, "action": r.action,
            "citation": r.citation, "forceable": r.forceable})
    return {"package_id": pkg.package_id, "gate": pkg.body.gate.model_dump(mode="json"),
            "issues_by_sheet": by_sheet, "disclaimer": DISCLAIMER}


def review(intake: Path, evidence: Path | None, out_root: Path, *, root: Path | None = None,
           edition_id: str | None = None, as_of: dt.date | None = None, show_pii: bool = False,
           progress: Progress | None = None) -> tuple[Path, ReviewPackage]:
    root = root or find_root()
    pkg = build_package(root, intake, evidence, edition_id=edition_id, as_of=as_of, progress=progress)
    with stage(progress, "publish_review") as s:
        path = _publish_review(pkg, root, out_root, edition_id, show_pii)
        s.update(bundle=path.name)
    return path, pkg


def _publish_review(pkg: ReviewPackage, root: Path, out_root: Path, edition_id: str | None,
                    show_pii: bool) -> Path:
    name = f"review-{pkg.package_id}{'-pii' if show_pii else ''}"
    existing = out_root / name
    if existing.exists():
        manifest = existing / "BUNDLE.json"
        meta = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}
        if meta.get("package_sha256") == pkg.package_sha256:
            return existing
        raise FormPilotError("BUNDLE_EXISTS", f"{existing} exists with different content")
    r = resolve(root, edition_id)
    with Bundle(out_root, name, "review") as b:
        b.write_json("review.json", pkg.model_dump(mode="json"))
        b.write_json("validation_summary.json", validation_summary(pkg))
        b.write_json("coverage.json", pkg.body.coverage.model_dump(mode="json"))
        b.write_text("coverage.txt", coverage_text(pkg.body.coverage, f"{pkg.body.form.form_id} form mapping coverage "
                                                   f"({pkg.body.form.edition_id})"))
        pages = render_pdfium(r.form_path)
        for i, img in enumerate(pages, start=1):
            to_png(img, b.path(f"pages/page-{i}.png"))
        b.write_text("report.html", render_report(pkg, stage="review", inventory=r.inventory, page_count=len(pages),
                                                  show_pii=show_pii, sensitive=r.schema.sensitive_keys()))
        _write_ui_views(pkg, b, r.inventory, r.schema.sensitive_keys(), show_pii)
        path = b.commit({"package_id": pkg.package_id, "package_sha256": pkg.package_sha256,
                         "gate": pkg.body.gate.state.value, "contains_unredacted_pii": show_pii})
    return path


def _write_ui_views(pkg: ReviewPackage, b: Bundle, inventory: Any, sensitive: frozenset[str], show_pii: bool) -> None:
    """fields.json and extraction.json for the dashboard, plus an image snippet of every extracted value."""
    fields, extraction = ui_views(pkg, inventory, sensitive, show_pii)
    b.write_json("fields.json", fields)
    b.write_json("extraction.json", extraction)
    ev_dir = Path(pkg.locator.evidence_dir) if pkg.locator.evidence_dir else None
    if ev_dir is None:
        return
    for doc in extraction["documents"]:
        for row in doc["rows"]:
            if row["snippet"] and row["bbox"]:
                render_snippet(ev_dir / doc["filename"], row["page"], row["bbox"], b.path(row["snippet"]),
                               redact=row["key"] in sensitive and not show_pii)


def approve(review_json: Path, approved_by: str, *, ack_warnings: bool = False, force: bool = False) -> Path:
    data = json.loads(review_json.read_text(encoding="utf-8"))
    pkg = ReviewPackage.model_validate(data)
    # The review file itself must be the untampered package it claims to be.
    if sha256_json(pkg.body) != pkg.package_sha256:
        raise FormPilotError("APPROVAL_REFUSED", "review.json body does not match its package_sha256 (edited?)")
    bundle_dir = review_json.parent
    problems = verify_bundle(bundle_dir)
    if problems:
        raise FormPilotError("APPROVAL_REFUSED", f"review bundle is not intact: {problems[0]}")
    m = create_approval(pkg, approved_by, ack_warnings=ack_warnings, force=force)
    out = bundle_dir.parent / "approvals" / f"{m.approval_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(m.model_dump_json(indent=2) + "\n")
    return out


def fill(approval_path: Path, out_root: Path, *, renderers: dict[str, Renderer] | None = None,
         show_pii: bool = False, now: dt.datetime | None = None,
         progress: Progress | None = None) -> tuple[Path, dict[str, Any]]:
    try:
        return _fill(approval_path, out_root, renderers=renderers, show_pii=show_pii, now=now, progress=progress)
    except FormPilotError as exc:
        write_failure(out_root, exc.code, exc.message, {k: v for k, v in exc.details.items()
                                                        if k in {"component", "reasons", "blocking_rules",
                                                                 "verification"}})
        raise


def _fill(approval_path: Path, out_root: Path, *, renderers: dict[str, Renderer] | None, show_pii: bool,
          now: dt.datetime | None, progress: Progress | None) -> tuple[Path, dict[str, Any]]:
    with stage(progress, "check_approval") as s:
        m = ApprovalManifest.model_validate_json(approval_path.read_text(encoding="utf-8"))
        check_approval_file(m, now=now)
        s.update(approval_id=m.approval_id, approved_by=m.approved_by, signed=m.hmac_sha256 is not None)
    root = Path(m.locator.root)
    if not (root / "forms" / "manifest.yaml").is_file():
        root = find_root()
    evidence = Path(m.locator.evidence_dir) if m.locator.evidence_dir else None
    with stage(progress, "rehash_inputs") as s:
        rebuilt = build_package(root, Path(m.locator.intake_path), evidence, edition_id=m.locator.edition_id,
                                as_of=dt.date.fromisoformat(m.validation_as_of))
        verify_against(m, rebuilt)
        s.update(package_id=rebuilt.package_id, matches_approval=True)

    env_now = fingerprint(root)
    repro = compare(m.environment, env_now)
    r = resolve(root, m.locator.edition_id)
    records = rebuilt.body.records
    allowed_ro = frozenset(s.pdf_field for s in r.mapping.fields if s.read_only_ok)
    values = resolve_checkbox_exports(pdf_values(records), r.inventory, allowed_ro)
    leaked = [x.pdf_field for x in records if x.state is ProvenanceState.HUMAN_REQUIRED and x.pdf_field in values]
    if leaked:
        raise FormPilotError("HUMAN_FIELD_VIOLATION", f"human-only fields would be filled: {leaked}")
    blank_sha_before = sha256_file(r.form_path)
    if renderers is None:
        renderers = available_renderers()
        if len(renderers) < 2:  # fail before filling anything, with a fix the user can act on
            raise FormPilotError("RENDERER_MISSING", "visual verification needs two independent renderers, but "
                                 "Poppler's pdftoppm was not found. " + POPPLER_HELP)

    with Bundle(out_root, rebuilt.package_id, "final") as b:
        pdf_path = b.path("I-90-filled.pdf")
        with stage(progress, "fill_pdf") as s:
            fill_info = fill_pdf(r.form_path, pdf_path, values, strip_xfa=r.inventory.has_xfa)
            s.update(mode=fill_info.mode, fields=len(values), signature_kept=fill_info.original_revision_preserved)
        report = verify(r.form_path, pdf_path, values, records, r.inventory, renderers, progress=progress)
        report["fill"] = fill_info.to_json()
        for problem in _fill_integrity(fill_info, r.form_path, pdf_path):
            report["ok"] = False
            report.setdefault("integrity_failures", []).append(problem)
        renders = report.pop("_renders")
        if sha256_file(r.form_path) != blank_sha_before:
            report["ok"] = False
            report.setdefault("integrity_failures", []).append("original blank form was modified")
        report["reverification"] = {"performed": "full (levels 1-3)", "reason": "always performed; environment "
                                    "changed since approval" if repro else "always performed"}
        if not report["ok"]:
            raise FormPilotError("VERIFICATION_FAILED", "the filled PDF failed verification; nothing was published",
                                 details={"verification": _failure_digest(report)})

        emit = progress or noop
        emit("publish_bundle", "running", {})
        approved_at = m.approved_at
        for rec in records:
            if rec.review.required:
                rec.review.status = "approved"
                rec.review.reason = f"{rec.review.reason} — approved in {m.approval_id} ({approved_at})"
        audit = {
            "audit_version": 1,
            "status": "complete",
            "generated_at": (now or dt.datetime.now(dt.UTC)).isoformat(timespec="seconds"),
            "disclaimer": DISCLAIMER,
            "package": {"package_id": rebuilt.package_id, "package_sha256": rebuilt.package_sha256,
                        "hashes": rebuilt.hashes.model_dump(), "validation_as_of": rebuilt.body.validation_as_of,
                        "form": rebuilt.body.form.model_dump(), "mapping": rebuilt.body.mapping.model_dump(),
                        "inputs": rebuilt.body.inputs.model_dump()},
            "approval": m.model_dump(mode="json"),
            "environment": {"at_approval": m.environment, "at_fill": env_now, "reproducibility_warnings": repro},
            "gate": rebuilt.body.gate.model_dump(mode="json"),
            "fields": [x.model_dump(mode="json") for x in records],
            "validation": [x.model_dump(mode="json") for x in rebuilt.body.validation],
            "coverage": {"status": rebuilt.body.coverage.status, "counts": rebuilt.body.coverage.counts},
            "verification": report,
            "evidence_documents": [d.model_dump() for d in rebuilt.body.profile.documents],
        }
        b.write_json("audit.json", audit)
        b.write_json("verification.json", report)
        b.write_json("validation_summary.json", validation_summary(rebuilt))
        b.write_json("coverage.json", rebuilt.body.coverage.model_dump(mode="json"))
        b.write_text("coverage.txt", coverage_text(rebuilt.body.coverage, "I-90 form mapping coverage"))
        b.write_bytes("approval.json", approval_path.read_bytes())
        page_imgs = renders.get("pdfium") if show_pii else None
        for i, img in enumerate(page_imgs or render_pdfium(r.form_path), start=1):
            to_png(img, b.path(f"pages/page-{i}.png"))
        b.write_text("report.html", render_report(rebuilt, stage="final", inventory=r.inventory,
                                                  page_count=r.inventory.page_count, show_pii=show_pii,
                                                  sensitive=r.schema.sensitive_keys(), approval=m,
                                                  verification=report, repro=repro, pages_filled=show_pii))
        path = b.commit({"package_id": rebuilt.package_id, "package_sha256": rebuilt.package_sha256,
                         "approval_id": m.approval_id, "verification_ok": True,
                         "reproducibility_warnings": len(repro), "contains_unredacted_pii": show_pii})
    emit("publish_bundle", "done", {"bundle": path.name})
    return path, audit


def _fill_integrity(info: FillInfo, blank: Path, filled: Path) -> list[str]:
    """For incremental saves, prove the original revision (and any usage-rights signature over it) is intact."""
    if info.mode != "incremental":
        return []
    problems = []
    original = blank.read_bytes()
    if not filled.read_bytes().startswith(original):
        problems.append("incremental save did not preserve the original bytes")
    reader = PdfReader(filled)
    if reader.pdf_header != info.pdf_header:
        problems.append(f"PDF version changed: {info.pdf_header} -> {reader.pdf_header}")
    if info.usage_rights_signed:
        root = cast(DictionaryObject, reader.trailer["/Root"].get_object())
        sig = cast(DictionaryObject, cast(DictionaryObject, root["/Perms"].get_object())["/UR3"].get_object())
        a, b, c, d = (int(cast(int, x)) for x in cast(list[Any], sig["/ByteRange"]))
        if a != 0 or c + d != len(original):
            problems.append("usage-rights signature no longer covers the original revision")
    return problems


def _failure_digest(report: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for lvl in ("level1_dictionary", "level2_appearance"):
        out[lvl] = report[lvl]["failures"][:10]
    out["level3_visual"] = {k: v.get("failures", [])[:10] for k, v in report["level3_visual"].items()}
    return out
