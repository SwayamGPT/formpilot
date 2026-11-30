"""Typed data model shared by every pipeline stage.

The intermediate representation (``ClientProfile``) is deliberately independent of
both the intake format (Excel today) and the target form (I-90 today), so other
loaders and other forms can be added without touching validation or provenance.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Scalar = str | int | bool | list[str] | None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------- sources


class SourceReference(Frozen):
    """Where a value came from. Exactly one of (sheet+cell) or (doc_id[+page]) is set."""

    kind: Literal["intake", "evidence", "rule"]
    document: str
    sheet: str | None = None
    cell: str | None = None
    label: str | None = None
    doc_id: str | None = None
    page: int | None = None
    location: str | None = None
    # Box on the page the value was read from (PDF points, bottom-left origin); set for extracted values.
    bbox: list[float] | None = None
    # Reliability of the *source*, which is a different thing from extraction confidence,
    # validation status, or human verification.
    reliability: Literal["client_reported", "document_seeded", "document_extracted", "approved_rule"]

    @property
    def ref(self) -> str:
        if self.sheet and self.cell:
            return f"{self.sheet}!{self.cell}"
        if self.doc_id:
            return f"{self.doc_id} p.{self.page}" if self.page else self.doc_id
        return self.document


class Confidence(Frozen):
    """Extraction confidence. Never evidence that the underlying information is true."""

    value: float | None = None
    method: Literal["not_scored", "extraction_engine"] = "not_scored"
    reason: str = "Source is manually structured"


class ConflictingValue(Frozen):
    value: Scalar
    source: SourceReference


class Conflict(Frozen):
    key: str
    message: str
    values: list[ConflictingValue]


class FieldValue(Strict):
    key: str
    value: Scalar
    value_type: str
    sources: list[SourceReference] = Field(default_factory=list)
    corroborated_by: list[SourceReference] = Field(default_factory=list)
    conflict: Conflict | None = None
    parse_error: str | None = None
    raw: str | None = None
    confidence: Confidence = Field(default_factory=Confidence)

    @property
    def present(self) -> bool:
        return self.value not in (None, "", [])


class EvidenceDocumentInfo(Frozen):
    id: str
    filename: str
    type: str
    fictional: bool
    description: str | None = None
    source_file: str
    extraction: Literal["manually_seeded", "pdf_text"] = "manually_seeded"
    pages: int | None = None


class ExtractionNote(Frozen):
    """Something extraction could not do (no text layer, unknown document, missing label). Never a value."""

    doc_id: str
    document: str
    message: str
    action: str


class ClientProfile(Strict):
    values: dict[str, FieldValue]
    documents: list[EvidenceDocumentInfo] = Field(default_factory=list)
    extraction_notes: list[ExtractionNote] = Field(default_factory=list)

    def get(self, key: str) -> FieldValue | None:
        return self.values.get(key)

    def val(self, key: str) -> Scalar:
        fv = self.values.get(key)
        return fv.value if fv is not None and fv.conflict is None else None

    def present(self, key: str) -> bool:
        fv = self.values.get(key)
        return fv is not None and fv.present

    def refs(self, *keys: str) -> list[SourceReference]:
        out: list[SourceReference] = []
        for k in keys:
            fv = self.values.get(k)
            if fv is not None:
                out.extend(fv.sources)
        return out


# --------------------------------------------------------------------------- validation


class Severity(StrEnum):
    PASSED = "passed"
    WARNING = "warning"
    ERROR = "error"


class Category(StrEnum):
    STRUCTURAL = "structural"
    SEMANTIC = "semantic"
    CROSS_FIELD = "cross_field"
    ELIGIBILITY = "eligibility"
    SOURCE_CONSISTENCY = "source_consistency"
    INTEGRITY = "integrity"


#: Categories whose errors can be overridden by ``--force`` in authorised testing.
FORCEABLE_CATEGORIES = frozenset({Category.STRUCTURAL, Category.SEMANTIC, Category.CROSS_FIELD})


class ValidationResult(Frozen):
    rule: str
    category: Category
    status: Severity
    message: str
    keys: list[str] = Field(default_factory=list)
    source_ref: str | None = None
    source_refs: list[str] = Field(default_factory=list)
    actual_value: str | None = None  # always redacted when sensitive
    expected: str | None = None
    action: str | None = None
    citation: str | None = None

    @property
    def forceable(self) -> bool:
        return self.category in FORCEABLE_CATEGORIES


# --------------------------------------------------------------------------- provenance


class ProvenanceState(StrEnum):
    DIRECT = "direct"
    TRANSFORMED = "transformed"
    DERIVED = "derived"
    CONSTANT = "constant"
    MISSING = "missing"
    CONFLICT = "conflict"
    NOT_APPLICABLE = "not_applicable"
    HUMAN_REQUIRED = "human_required"


class Transformation(Frozen):
    type: str
    original: Scalar
    applied: Scalar


class FieldValidation(Strict):
    status: Literal["passed", "warning", "error", "not_run"] = "not_run"
    rules: list[str] = Field(default_factory=list)
    results: list[ValidationResult] = Field(default_factory=list)


class ReviewInfo(Strict):
    required: bool = False
    status: Literal["not_required", "pending", "approved"] = "not_required"
    reason: str | None = None


class FieldRecord(Strict):
    id: str
    pdf_field: str
    form_item: str
    label: str
    part: int
    page: int | None = None
    kind: Literal["text", "checkbox", "radio", "choice", "signature"]
    value: str | bool | None = None  # what is (or would be) written to the PDF
    display_value: str | None = None  # human-readable form of value
    state: ProvenanceState
    reason: str | None = None
    keys: list[str] = Field(default_factory=list)
    source_refs: list[SourceReference] = Field(default_factory=list)
    transformation: Transformation | None = None
    derivation: str | None = None
    confidence: Confidence | None = None
    validation: FieldValidation = Field(default_factory=FieldValidation)
    review: ReviewInfo = Field(default_factory=ReviewInfo)

    @property
    def writes_value(self) -> bool:
        """True when the record puts something visible into the PDF."""
        if self.state in {ProvenanceState.MISSING, ProvenanceState.CONFLICT, ProvenanceState.NOT_APPLICABLE,
                          ProvenanceState.HUMAN_REQUIRED}:
            return False
        if self.kind == "checkbox":
            return self.value is True
        return self.value not in (None, "")


# --------------------------------------------------------------------------- coverage


class CoverageClass(StrEnum):
    MAPPED = "mapped"
    HUMAN_ONLY = "human_only"
    UNSUPPORTED = "unsupported"
    NOT_APPLICABLE = "not_applicable"
    UNMAPPED = "unmapped"


class CoverageEntry(Frozen):
    pdf_field: str
    field_type: str
    pages: list[int]
    widgets: int
    classification: CoverageClass
    mapping_ids: list[str] = Field(default_factory=list)
    reason: str | None = None


class CoverageReport(Strict):
    total_discovered: int
    counts: dict[str, int]
    status: Literal["COMPLETE", "REVIEW_REQUIRED", "BROKEN"]
    entries: list[CoverageEntry]
    mapped_but_missing_in_pdf: list[str] = Field(default_factory=list)
    type_mismatches: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- gate / package


class GateState(StrEnum):
    BLOCKED = "BLOCKED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"


class GateDecision(Strict):
    state: GateState
    reasons: list[str]
    counts: dict[str, int]
    blocking_rules: list[str] = Field(default_factory=list)
    forceable: bool = False


class FormRef(Frozen):
    form_id: str
    edition_id: str
    official: bool
    sha256: str
    page_count: int
    file: str


class MappingRef(Frozen):
    version: str
    sha256: str
    file: str
    intake_schema_sha256: str


class EvidenceFileHash(Frozen):
    path: str
    sha256: str


class InputRef(Frozen):
    intake_name: str
    intake_sha256: str
    evidence_sha256: str
    evidence_files: list[EvidenceFileHash]


class ReviewPackageBody(Strict):
    """Everything the reviewer approves. Canonically hashed; contains no timestamps or paths."""

    schema_version: Literal[1] = 1
    validation_as_of: str  # ISO date the date-relative rules were evaluated on
    form: FormRef
    mapping: MappingRef
    inputs: InputRef
    profile: ClientProfile
    records: list[FieldRecord]
    validation: list[ValidationResult]
    coverage: CoverageReport
    gate: GateDecision


class ComponentHashes(Frozen):
    input_sha256: str
    evidence_sha256: str
    mapping_sha256: str
    form_sha256: str
    validation_sha256: str


class Locator(Frozen):
    """Where to find the inputs again. Not hashed: moving files does not invalidate approval."""

    root: str
    intake_path: str
    evidence_dir: str | None
    edition_id: str


class ReviewPackage(Strict):
    package_id: str
    package_sha256: str
    hashes: ComponentHashes
    body: ReviewPackageBody
    environment: dict[str, str]
    created_at: str
    locator: Locator


class ApprovalManifest(Strict):
    approval_id: str
    approved_by: str  # a recorded label, NOT proof of identity
    approved_at: str
    package_id: str
    package_sha256: str
    input_sha256: str
    evidence_sha256: str
    mapping_sha256: str
    form_sha256: str
    validation_sha256: str
    review_state: GateState
    validation_as_of: str
    warnings_acknowledged: bool
    forced: bool = False
    environment: dict[str, str]
    locator: Locator
    status: Literal["approved"] = "approved"
    hmac_sha256: str | None = None
