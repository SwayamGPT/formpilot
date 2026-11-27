"""Evidence *ingestion* (not extraction).

Each YAML file describes one fictional evidence document and the field values that were
**manually seeded** as if extracted from it. FormPilot does not OCR or parse the document
itself; it ingests this metadata and *reconciles* it against the intake (normalize.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from formpilot.config import safe_load_yaml
from formpilot.errors import FormPilotError
from formpilot.loaders.types import KeySpec, parse_value
from formpilot.models import Scalar

MAX_EVIDENCE_FILES = 25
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


@dataclass(frozen=True)
class EvidenceSet:
    documents: list[tuple[EvidenceDocument, str]]  # (document, source yaml file name)
    values: list[EvidenceValue]


def load_evidence(evidence_dir: Path | None, specs: dict[str, KeySpec]) -> EvidenceSet:
    if evidence_dir is None:
        return EvidenceSet(documents=[], values=[])
    base = evidence_dir.resolve()
    if not base.is_dir():
        raise FormPilotError("EVIDENCE_NOT_FOUND", f"evidence directory {evidence_dir} does not exist")
    files = sorted(p for p in base.iterdir() if p.suffix.lower() in {".yaml", ".yml"})
    if len(files) > MAX_EVIDENCE_FILES:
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
    return EvidenceSet(documents=docs, values=values)
