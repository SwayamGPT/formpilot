"""Build the immutable ``ReviewPackage``: the single object that links validation, approval and
PDF generation. Building twice from unchanged inputs (same ``as_of`` date) yields the same
``package_sha256``, which is how ``fill`` proves it is generating exactly what was approved."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

from formpilot.config import load_manifest, resolve_in_root
from formpilot.coverage import build_coverage
from formpilot.environment import fingerprint
from formpilot.gate import attach_results, decide, fit_results, integrity_results
from formpilot.integrity import evidence_dir_hashes, sha256_file, sha256_json
from formpilot.loaders.evidence import load_evidence
from formpilot.loaders.xlsx import IntakeSchema, load_intake, load_intake_schema
from formpilot.mapping import MappingSpec, build_records, load_mapping
from formpilot.models import (
    ComponentHashes,
    FormRef,
    InputRef,
    Locator,
    MappingRef,
    ReviewPackage,
    ReviewPackageBody,
)
from formpilot.normalize import build_profile
from formpilot.pdf_utils import Inventory, inspect_pdf
from formpilot.progress import Progress, stage
from formpilot.rules import Context, run_validation, validate_rule_names

FORM_ID = "I-90"


@dataclass
class Resolved:
    """Paths and parsed config for one run (not hashed)."""

    root: Path
    form_path: Path
    mapping_path: Path
    schema_path: Path
    mapping: MappingSpec
    schema: IntakeSchema
    inventory: Inventory
    edition_id: str
    official: bool
    manifest_sha256: str


def resolve(root: Path, edition_id: str | None = None) -> Resolved:
    manifest = load_manifest(root)
    _form, edition = manifest.edition(FORM_ID, edition_id)
    form_path = resolve_in_root(root, edition.file)
    mapping_path = resolve_in_root(root, edition.mapping)
    schema_path = root / "schemas" / "intake.schema.yaml"
    return Resolved(root=root, form_path=form_path, mapping_path=mapping_path, schema_path=schema_path,
                    mapping=load_mapping(mapping_path), schema=load_intake_schema(schema_path),
                    inventory=inspect_pdf(form_path), edition_id=edition.edition_id, official=edition.official,
                    manifest_sha256=edition.sha256)


def validation_hash(body: ReviewPackageBody) -> str:
    return sha256_json({"validation": [r.model_dump(mode="json") for r in body.validation],
                        "gate": body.gate.model_dump(mode="json")})


def build_package(root: Path, intake_path: Path, evidence_dir: Path | None, *, edition_id: str | None = None,
                  as_of: dt.date | None = None, progress: Progress | None = None) -> ReviewPackage:
    as_of = as_of or dt.date.today()
    r = resolve(root, edition_id)
    form_sha = sha256_file(r.form_path)
    mapping_sha = sha256_file(r.mapping_path)
    schema_sha = sha256_file(r.schema_path)

    with stage(progress, "load_intake") as s:
        intake = load_intake(intake_path, r.schema)
        intake_sha = sha256_file(intake_path)
        s.update(values=len(intake.values), sha=intake_sha[:12])
    specs = r.schema.specs()
    with stage(progress, "load_evidence") as s:
        evidence = load_evidence(evidence_dir, specs, root)
        ev_sha, ev_files = evidence_dir_hashes(evidence_dir)
        s.update(documents=len(evidence.documents), values=len(evidence.values),
                 extracted=sum(1 for v in evidence.values if v.method == "pdf_text"), notes=len(evidence.notes))
    with stage(progress, "normalize") as s:
        profile = build_profile(intake, evidence, specs)
        s.update(corroborated=sum(bool(v.corroborated_by) for v in profile.values.values()),
                 conflicts=sum(v.conflict is not None for v in profile.values.values()))
    with stage(progress, "map_fields") as s:
        choices = {n: f.options for n, f in r.inventory.fields.items() if f.field_type == "/Ch"}
        records = build_records(profile, r.mapping, r.inventory.first_page(), choices)
        s.update(fields=len(records), filled=sum(rec.writes_value for rec in records))
    with stage(progress, "validate") as s:
        ctx = Context(today=as_of, sensitive=r.schema.sensitive_keys(), mapping=r.mapping)
        results = run_validation(profile, records, ctx)
        results += fit_results(records, r.inventory)
        s.update(rules=len(results), errors=sum(x.status.value == "error" for x in results),
                 warnings=sum(x.status.value == "warning" for x in results))
    with stage(progress, "coverage") as s:
        coverage = build_coverage(r.inventory, r.mapping)
        s.update(coverage=coverage.status, fields=coverage.total_discovered, unmapped=coverage.counts["unmapped"])

    problems = []
    if form_sha != r.manifest_sha256:
        problems.append(f"form file sha256 {form_sha[:12]}… does not match the manifest ({r.manifest_sha256[:12]}…)")
    if r.mapping.form_sha256 != form_sha or r.mapping.edition_id != r.edition_id:
        problems.append(f"mapping was built for edition {r.mapping.edition_id} ({r.mapping.form_sha256[:12]}…), "
                        f"not for {r.edition_id} ({form_sha[:12]}…)")
    if r.inventory.classification == "dynamic-xfa":
        problems.append("form is dynamic XFA with no AcroForm widgets; it cannot be filled reliably")
    with stage(progress, "gate") as s:
        results += integrity_results(coverage, validate_rule_names(r.mapping), not problems, "; ".join(problems))
        attach_results(records, results, r.mapping)
        gate = decide(records, results)
        s.update(state=gate.state.value, errors=gate.counts["errors"], warnings=gate.counts["warnings"])

    body = ReviewPackageBody(
        validation_as_of=as_of.isoformat(),
        form=FormRef(form_id=FORM_ID, edition_id=r.edition_id, official=r.official, sha256=form_sha,
                     page_count=r.inventory.page_count, file=r.form_path.relative_to(root).as_posix()),
        mapping=MappingRef(version=r.mapping.mapping_version, sha256=mapping_sha,
                           file=r.mapping_path.relative_to(root).as_posix(), intake_schema_sha256=schema_sha),
        inputs=InputRef(intake_name=intake_path.name, intake_sha256=intake_sha, evidence_sha256=ev_sha,
                        evidence_files=ev_files),
        profile=profile, records=records, validation=results, coverage=coverage, gate=gate,
    )
    with stage(progress, "package_hash") as s:
        package_sha = sha256_json(body)
        s.update(package_id=f"PKG-{package_sha[:12]}")
    hashes = ComponentHashes(input_sha256=intake_sha, evidence_sha256=ev_sha,
                             mapping_sha256=sha256_json([mapping_sha, schema_sha]), form_sha256=form_sha,
                             validation_sha256=validation_hash(body))
    return ReviewPackage(
        package_id=f"PKG-{package_sha[:12]}", package_sha256=package_sha, hashes=hashes, body=body,
        environment=fingerprint(root), created_at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        locator=Locator(root=str(root), intake_path=str(intake_path.resolve()),
                        evidence_dir=str(evidence_dir.resolve()) if evidence_dir else None, edition_id=r.edition_id),
    )
