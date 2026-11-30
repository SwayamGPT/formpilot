"""Evidence loading: text PDFs are *extracted*, YAML metadata is *ingested*.

* ``*.pdf``: a supporting document (permanent resident card, marriage certificate, passport). Values are
  extracted from its text layer by :mod:`formpilot.loaders.documents`, each with its page and bounding box.
* ``*.yaml``: hand-written metadata for a document, values **manually seeded** as if extracted. Kept for
  documents FormPilot cannot read; a YAML file naming a PDF takes precedence over extracting that PDF.

Either way the values are then *reconciled* against the intake (normalize.py): corroborated, used to fill a blank,
or reported as a conflict. Never silently chosen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from formpilot.config import safe_load_yaml
from formpilot.errors import FormPilotError
from formpilot.loaders.types import KeySpec, parse_value
from formpilot.models import Scalar

MAX_EVIDENCE_FILES = 25
EXTRACTED = "pdf_text"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")

DOCUMENT_TYPES = ("permanent_resident_card", "passport", "name_change_document", "birth_certificate", "other")


class EvidenceDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^DOC-\d{3}$")
    filename: str
    type: Literal["permanent_resident_card", "passport", "name_change_document", "birth_certificate", "other"]
    fictional: Literal[True]
    description: str | None = None

    @field_validator("filename")
    @classmethod
    def _safe_filename(cls, v: str) -> str:
        if not _SAFE_NAME.match(v) or ".." in v:
            raise ValueError("filename must be a bare file name (no paths, no '..')")
        return v


class ExtractedField(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    value: str | int | bool | None
    page: int = Field(ge=1, le=500)
    extraction_method: Literal["manually_seeded"]
    source_location: str


class EvidenceFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    document: EvidenceDocument
    extracted_fields: list[ExtractedField]


@dataclass(frozen=True)
class EvidenceValue:
    key: str
    value: Scalar
    doc_id: str
    doc_type: str
    filename: str
    page: int
    location: str
    source_file: str
    parse_error: str | None
    method: str = "manually_seeded"  # or "pdf_text"
    bbox: list[float] | None = None  # PDF points, bottom-left origin
    printed: str | None = None  # the text as printed on the document


@dataclass(frozen=True)
class ExtractionNote:
    doc_id: str
    filename: str
    message: str
    action: str


@dataclass(frozen=True)
class EvidenceSet:
    documents: list[tuple[EvidenceDocument, str]]  # (document, source file name)
    values: list[EvidenceValue]
    notes: list[ExtractionNote] = field(default_factory=list)
    methods: dict[str, str] = field(default_factory=dict)  # doc id -> "manually_seeded" | "pdf_text"
    pages: dict[str, int] = field(default_factory=dict)  # doc id -> page count (extracted PDFs)


def load_evidence(evidence_dir: Path | None, specs: dict[str, KeySpec], root: Path | None = None) -> EvidenceSet:
    if evidence_dir is None:
        return EvidenceSet(documents=[], values=[])
    base = evidence_dir.resolve()
    if not base.is_dir():
        raise FormPilotError("EVIDENCE_NOT_FOUND", f"evidence directory {evidence_dir} does not exist")
    files = sorted(p for p in base.iterdir() if p.suffix.lower() in {".yaml", ".yml"})
    pdfs = sorted(p for p in base.iterdir() if p.suffix.lower() == ".pdf")
    if len(files) + len(pdfs) > MAX_EVIDENCE_FILES:
        raise FormPilotError("INPUT_REJECTED", f"more than {MAX_EVIDENCE_FILES} evidence files")
    docs: list[tuple[EvidenceDocument, str]] = []
    values: list[EvidenceValue] = []
    seen_ids: set[str] = set()
    for f in files:
        if f.is_symlink() or not f.resolve().is_relative_to(base):
            raise FormPilotError("INPUT_REJECTED", f"{f.name}: evidence files must be regular files inside the directory")
        try:
            ev = EvidenceFile.model_validate(safe_load_yaml(f))
        except ValidationError as exc:
            raise FormPilotError("EVIDENCE_SCHEMA", f"{f.name}: {exc.errors()[0]['loc']}: {exc.errors()[0]['msg']}") from exc
        doc = ev.document
        if doc.id in seen_ids:
            raise FormPilotError("EVIDENCE_SCHEMA", f"{f.name}: duplicate document id {doc.id}")
        seen_ids.add(doc.id)
        # the referenced document (if shipped) must stay inside the evidence directory
        if not (base / doc.filename).resolve().is_relative_to(base):
            raise FormPilotError("PATH_TRAVERSAL", f"{f.name}: document filename escapes evidence directory")
        docs.append((doc, f.name))
        for xf in ev.extracted_fields:
            spec = specs.get(xf.key)
            if spec is None:
                raise FormPilotError("EVIDENCE_SCHEMA", f"{f.name}: unknown key {xf.key!r}")
            value, err = parse_value(spec, xf.value)
            values.append(EvidenceValue(key=xf.key, value=value, doc_id=doc.id, doc_type=doc.type,
                                        filename=doc.filename, page=xf.page, location=xf.source_location,
                                        source_file=f.name, parse_error=err))
    seeded = {d.filename for d, _ in docs}
    out = EvidenceSet(documents=docs, values=values, methods={d.id: "manually_seeded" for d, _ in docs})
    _extract_pdfs([p for p in pdfs if p.name not in seeded], base, specs, root, out, seen_ids)
    return out


def _extract_pdfs(pdfs: list[Path], base: Path, specs: dict[str, KeySpec], root: Path | None, out: EvidenceSet,
                  seen_ids: set[str]) -> None:
    if not pdfs:
        return
    from formpilot.config import find_root
    from formpilot.loaders.documents import extract_document, load_templates

    templates = load_templates(root or find_root())
    next_id = max((int(i.split("-")[1]) for i in seen_ids), default=0) + 1
    for pdf in pdfs:
        if pdf.is_symlink() or not pdf.resolve().is_relative_to(base):
            raise FormPilotError("INPUT_REJECTED", f"{pdf.name}: evidence files must be regular files inside the "
                                 "directory")
        if not _SAFE_NAME.match(pdf.name):
            raise FormPilotError("INPUT_REJECTED", f"{pdf.name}: unsupported file name")
        doc_id = f"DOC-{next_id:03d}"
        next_id += 1
        res = extract_document(pdf, templates)
        doc = EvidenceDocument(id=doc_id, filename=pdf.name, type=res.doc_type or "other", fictional=True,
                               description=res.description or "Unrecognised document")
        out.documents.append((doc, pdf.name))
        out.methods[doc_id] = EXTRACTED
        out.pages[doc_id] = res.pages
        out.notes.extend(ExtractionNote(doc_id=doc_id, filename=pdf.name, message=m, action=a) for m, a in res.notes)
        for x in res.values:
            spec = specs.get(x.key)
            if spec is None:
                raise FormPilotError("TEMPLATE_SCHEMA", f"document template uses unknown intake key {x.key!r}")
            value, err = parse_value(spec, x.value)
            where = "right of" if x.placement == "right_of_label" else "below"
            out.values.append(EvidenceValue(
                key=x.key, value=value, doc_id=doc_id, doc_type=doc.type, filename=pdf.name, page=x.page,
                location=f"printed {where} the label '{x.label}'", source_file=pdf.name, parse_error=err,
                method=EXTRACTED, bbox=x.bbox, printed=x.text))
