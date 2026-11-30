"""Build the normalized ``ClientProfile`` and reconcile evidence against the intake.

Reconciliation never chooses a winner: if two sources disagree the value becomes a
``Conflict`` and every downstream stage treats it as unresolved.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable

from formpilot.loaders.evidence import EvidenceSet, EvidenceValue
from formpilot.loaders.types import KeySpec
from formpilot.loaders.xlsx import IntakeData
from formpilot.models import (
    ClientProfile,
    Confidence,
    Conflict,
    ConflictingValue,
    EvidenceDocumentInfo,
    ExtractionNote,
    FieldValue,
    Scalar,
    SourceReference,
)

INTAKE_CONFIDENCE = Confidence(value=None, method="not_scored", reason="Source is manually structured (intake workbook)")
EVIDENCE_CONFIDENCE = Confidence(value=None, method="not_scored",
                                 reason="Evidence metadata was manually seeded; no extraction engine scored it")
EXTRACTED_CONFIDENCE = Confidence(value=None, method="extraction_engine",
                                  reason="Read from the document's text layer at its printed label (no OCR, no "
                                  "probabilistic score); still to be checked by a person")


def _digits(v: Scalar) -> str:
    return re.sub(r"\D", "", str(v)) if v is not None else ""


def comparable(key: str, v: Scalar) -> Scalar:
    """Representation used only for *comparing* sources (never for output)."""
    if v is None:
        return None
    if key in {"a_number"}:
        return _digits(v).zfill(9)
    if key in {"ssn", "uscis_account_number", "daytime_phone", "mobile_phone"} or key.endswith("_zip"):
        return _digits(v)
    if isinstance(v, str):
        return re.sub(r"\s+", " ", v).strip().casefold()
    if isinstance(v, list):
        return sorted(x.casefold() for x in v)
    return v


# Document-type-specific targets: a permanent resident card shows the name *as on the card*,
# which is the prior name when the applicant's name has legally changed.
def _pr_card_target(key: str, profile_values: dict[str, FieldValue]) -> str:
    changed = profile_values.get("name_changed")
    if key in {"family_name", "given_name", "middle_name"} and changed is not None and changed.value is True:
        return f"prior_{key}"
    return key


TARGET_RESOLVERS: dict[str, Callable[[str, dict[str, FieldValue]], str]] = {
    "permanent_resident_card": _pr_card_target,
}


def evidence_ref(ev: EvidenceValue) -> SourceReference:
    extracted = ev.method == "pdf_text"
    return SourceReference(kind="evidence", document=ev.filename, doc_id=ev.doc_id, page=ev.page,
                           location=ev.location, label=f"{ev.doc_type}: {ev.key}", bbox=ev.bbox,
                           reliability="document_extracted" if extracted else "document_seeded")


def build_profile(intake: IntakeData, evidence: EvidenceSet, specs: dict[str, KeySpec]) -> ClientProfile:
    values: dict[str, FieldValue] = {}
    for key, spec in specs.items():
        rv = intake.values.get(key)
        if rv is None:
            values[key] = FieldValue(key=key, value=None, value_type=spec.type, confidence=INTAKE_CONFIDENCE)
            continue
        src = SourceReference(kind="intake", document=intake.file_name, sheet=rv.sheet, cell=rv.cell, label=rv.label,
                              reliability="client_reported", location=rv.source_note)
        values[key] = FieldValue(key=key, value=rv.value, value_type=spec.type, sources=[src],
                                 parse_error=rv.parse_error, raw=rv.raw, confidence=INTAKE_CONFIDENCE)

    for ev in evidence.values:
        resolver = TARGET_RESOLVERS.get(ev.doc_type)
        target = resolver(ev.key, values) if resolver else ev.key
        fv = values[target]
        ref = evidence_ref(ev)
        if ev.parse_error:
            fv.conflict = fv.conflict or Conflict(key=target, message=f"evidence {ev.doc_id} value unreadable: "
                                                  f"{ev.parse_error}", values=[ConflictingValue(value=ev.value,
                                                                                                source=ref)])
            continue
        if fv.conflict is not None:
            fv.conflict = Conflict(key=target, message=fv.conflict.message,
                                   values=[*fv.conflict.values, ConflictingValue(value=ev.value, source=ref)])
            continue
        if not fv.present:
            if fv.sources:  # intake row exists but is blank: evidence fills it, keeping both refs visible
                fv.sources = [ref, *fv.sources]
            else:
                fv.sources = [ref]
            fv.value = ev.value
            fv.confidence = EXTRACTED_CONFIDENCE if ev.method == "pdf_text" else EVIDENCE_CONFIDENCE
            continue
        if comparable(target, fv.value) == comparable(target, ev.value):
            fv.corroborated_by.append(ref)
            continue
        fv.conflict = Conflict(
            key=target,
            message=f"{fv.sources[0].ref} and {ref.ref} disagree",
            values=[ConflictingValue(value=fv.value, source=fv.sources[0]), ConflictingValue(value=ev.value, source=ref)],
        )

    _add_derived_values(values)
    docs = [EvidenceDocumentInfo(id=d.id, filename=d.filename, type=d.type, fictional=d.fictional,
                                 description=d.description, source_file=src,
                                 extraction="pdf_text" if evidence.methods.get(d.id) == "pdf_text" else "manually_seeded",
                                 pages=evidence.pages.get(d.id)) for d, src in evidence.documents]
    notes = [ExtractionNote(doc_id=n.doc_id, document=n.filename, message=n.message, action=n.action)
             for n in evidence.notes]
    return ClientProfile(values=values, documents=docs, extraction_notes=notes)


def _sixteenth_birthday(dob: dt.date) -> dt.date:
    try:
        return dob.replace(year=dob.year + 16)
    except ValueError:  # 29 February
        return dob.replace(year=dob.year + 16, day=28)


def _add_derived_values(values: dict[str, FieldValue]) -> None:
    """Profile values computed from other values, with every input cited as a source.

    ``card_expires_after_16th_birthday`` decides between Form I-90 reasons 2.g.1 and 2.g.2
    (Instructions, edition 01/20/25, pp.5-6). It is left out when an input is missing, unparseable or in
    conflict, so anything depending on it becomes ``missing`` rather than guessed.
    """
    dob, exp = values.get("date_of_birth"), values.get("card_expiration_date")
    inputs = [fv for fv in (dob, exp) if fv is not None]
    if len(inputs) != 2 or any(not fv.present or fv.conflict or fv.parse_error for fv in inputs):
        return
    assert dob is not None and exp is not None
    try:
        after = dt.date.fromisoformat(str(exp.value)) > _sixteenth_birthday(dt.date.fromisoformat(str(dob.value)))
    except ValueError:
        return
    values["card_expires_after_16th_birthday"] = FieldValue(
        key="card_expires_after_16th_birthday", value=after, value_type="boolean",
        sources=[*dob.sources, *exp.sources],
        confidence=Confidence(value=None, method="not_scored", reason="Computed from date of birth and card "
                              "expiration date"))
