"""Deterministic mapping engine: ``ClientProfile`` -> one ``FieldRecord`` per mapped PDF field.

Every mapped field produces a record, including blanks, and every record carries an
explicit provenance state. A value is only ever written when it traces to a source cell,
an evidence reference, a documented derivation, or an approved constant rule.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from formpilot.config import safe_load_yaml
from formpilot.errors import FormPilotError
from formpilot.models import (
    ClientProfile,
    FieldRecord,
    ProvenanceState,
    Scalar,
    SourceReference,
    Transformation,
)

# --------------------------------------------------------------------------- spec


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str | None = None
    equals: str | int | bool | None = None
    in_: list[str] | None = Field(default=None, alias="in")
    contains: str | None = None
    present: bool | None = None
    all: list[Condition] | None = None
    any: list[Condition] | None = None

    def referenced_keys(self) -> list[str]:
        out = [self.key] if self.key else []
        for sub in (self.all or []) + (self.any or []):
            out.extend(sub.referenced_keys())
        return out

    def evaluate(self, profile: ClientProfile) -> bool | None:
        """True/False, or None when a referenced value is unknown (missing or conflicting)."""
        if self.all is not None:
            results = [c.evaluate(profile) for c in self.all]
            if any(r is False for r in results):
                return False
            return None if any(r is None for r in results) else True
        if self.any is not None:
            results = [c.evaluate(profile) for c in self.any]
            if any(r is True for r in results):
                return True
            return None if any(r is None for r in results) else False
        assert self.key is not None
        v = profile.val(self.key)
        if self.present is not None:
            fv = profile.get(self.key)
            if fv is not None and fv.conflict is not None:
                return None
            return (v not in (None, "", [])) == self.present
        if v in (None, "", []):
            return None
        if self.contains is not None:
            return isinstance(v, list) and self.contains in v
        if self.in_ is not None:
            return v in self.in_
        return bool(v == self.equals)

    def describe(self) -> str:
        if self.all is not None:
            return " and ".join(c.describe() for c in self.all)
        if self.any is not None:
            return " or ".join(c.describe() for c in self.any)
        if self.present is not None:
            return f"{self.key} is {'present' if self.present else 'blank'}"
        if self.contains is not None:
            return f"{self.key} includes {self.contains!r}"
        if self.in_ is not None:
            return f"{self.key} in {{{', '.join(self.in_)}}}"
        return f"{self.key} = {self.equals!r}"


class FieldSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    form_item: str
    label: str
    part: int
    pdf_field: str
    kind: Literal["text", "checkbox", "radio", "choice", "signature"]
    source: str | None = None
    transform: str = "none"
    options: dict[str, str] | None = None  # radio: profile value -> export value
    derive: Condition | None = None  # checkbox: checked when condition is true
    constant: str | None = None
    constant_rule: str | None = None
    applies_when: Condition | None = None
    not_applicable_reason: str | None = None
    required: bool = False  # required whenever the field applies
    human_required: str | None = None
    review: str | None = None  # always flag for human review, with this reason
    read_only_ok: str | None = None  # why filling a field the PDF marks read-only is correct

    @model_validator(mode="after")
    def _one_strategy(self) -> FieldSpec:
        strategies = [self.source is not None and self.derive is None, self.derive is not None,
                      self.constant is not None, self.human_required is not None]
        if sum(strategies) != 1:
            raise ValueError(f"{self.id}: exactly one of source / derive / constant / human_required is required")
        if self.constant is not None and not self.constant_rule:
            raise ValueError(f"{self.id}: a constant needs an approved constant_rule")
        if self.kind == "radio" and self.source and not self.options:
            raise ValueError(f"{self.id}: radio fields need options")
        if self.kind == "checkbox" and self.derive is None and self.human_required is None:
            raise ValueError(f"{self.id}: checkbox fields must be derived")
        return self


class KeyValidation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    required: bool = False
    validators: list[str] = Field(default_factory=list)
    severity: Literal["error", "warning"] = "error"


class CoverageDecl(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pdf_field: str
    reason: str


class CoverageSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unsupported: list[CoverageDecl] = Field(default_factory=list)
    not_applicable: list[CoverageDecl] = Field(default_factory=list)


class MappingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mapping_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    form_id: str
    edition_id: str
    form_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    instructions_reference: str
    validation: dict[str, KeyValidation]
    fields: list[FieldSpec]
    coverage: CoverageSpec = Field(default_factory=CoverageSpec)

    @model_validator(mode="after")
    def _unique(self) -> MappingSpec:
        ids = [f.id for f in self.fields]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate field ids: {sorted(dupes)}")
        return self


def load_mapping(path: Path) -> MappingSpec:
    try:
        return MappingSpec.model_validate(safe_load_yaml(path))
    except ValueError as exc:
        raise FormPilotError("MAPPING_SCHEMA", f"{path.name}: {exc}") from exc


# --------------------------------------------------------------------------- transforms


def _date_mmddyyyy(v: Scalar) -> Scalar:
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return dt.date.fromisoformat(v).strftime("%m/%d/%Y")
    return v


def _a_number(v: Scalar) -> Scalar:
    d = re.sub(r"\D", "", str(v)) if v is not None else ""
    return d.zfill(9) if 7 <= len(d) <= 9 else v


def _digits(v: Scalar) -> Scalar:
    return re.sub(r"\D", "", str(v)) if v is not None else v


def _zip(v: Scalar) -> Scalar:
    d = re.sub(r"\D", "", str(v)) if v is not None else ""
    return f"{d[:5]}-{d[5:]}" if len(d) == 9 else (d if len(d) == 5 else v)


def _phone(v: Scalar) -> Scalar:
    d = re.sub(r"\D", "", str(v)) if v is not None else ""
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d if len(d) == 10 else v


def _zip5(v: Scalar) -> Scalar:
    d = re.sub(r"\D", "", str(v)) if v is not None else ""
    return d[:5] if len(d) in (5, 9) else v


def _weight3(v: Scalar) -> str:
    """Form I-90 Instructions (01/20/25) p.8: unknown, under 30 or over 699 pounds is entered as "000"."""
    return f"{v:03d}" if isinstance(v, int) and not isinstance(v, bool) and 30 <= v <= 699 else "000"


def _int_string(v: Scalar) -> Scalar:
    return str(int(v)) if isinstance(v, int) and not isinstance(v, bool) else v


TRANSFORMS: dict[str, Callable[[Scalar], Scalar]] = {
    "zip5": _zip5,
    "int_string": _int_string,
    "weight_digit_1": lambda v: _weight3(v)[0],
    "weight_digit_2": lambda v: _weight3(v)[1],
    "weight_digit_3": lambda v: _weight3(v)[2],
    "none": lambda v: v,
    "upper": lambda v: v.upper() if isinstance(v, str) else v,
    "date_mmddyyyy": _date_mmddyyyy,
    "a_number_digits": _a_number,
    "digits": _digits,
    "zip": _zip,
    "phone_digits": _phone,
    "to_string": lambda v: None if v is None else str(v),
}


# --------------------------------------------------------------------------- engine


def _all_keys(spec: FieldSpec) -> list[str]:
    keys: list[str] = []
    if spec.source:
        keys.append(spec.source)
    if spec.derive:
        keys.extend(spec.derive.referenced_keys())
    if spec.applies_when:
        keys.extend(spec.applies_when.referenced_keys())
    return list(dict.fromkeys(keys))


def _key_required(mapping: MappingSpec, key: str) -> bool:
    kv = mapping.validation.get(key)
    return bool(kv and kv.required)


def build_records(profile: ClientProfile, mapping: MappingSpec, pages: dict[str, int],
                  choices: dict[str, dict[str, str]] | None = None) -> list[FieldRecord]:
    """``choices`` maps choice-field names to the form's own option list; values outside it are not written."""
    records: list[FieldRecord] = []
    for spec in mapping.fields:
        rec = _build_one(profile, mapping, spec, pages.get(spec.pdf_field))
        options = (choices or {}).get(spec.pdf_field)
        if spec.kind == "choice" and rec.writes_value and options is not None and str(rec.value) not in options:
            rec = rec.model_copy(update={
                "state": ProvenanceState.MISSING, "value": None, "display_value": None,
                "reason": f"Value {rec.value!r} is not one of the options the form offers for {spec.form_item}"})
        records.append(rec)
    return records


def _base(spec: FieldSpec, page: int | None, **kw: Any) -> FieldRecord:
    return FieldRecord(id=spec.id, pdf_field=spec.pdf_field, form_item=spec.form_item, label=spec.label,
                       part=spec.part, page=page, kind=spec.kind, keys=kw.pop("keys", []), **kw)


def _build_one(profile: ClientProfile, mapping: MappingSpec, spec: FieldSpec, page: int | None) -> FieldRecord:
    keys = _all_keys(spec)

    if spec.human_required is not None:
        applies = spec.applies_when.evaluate(profile) if spec.applies_when else True
        if applies is False:
            return _base(spec, page, keys=keys, state=ProvenanceState.NOT_APPLICABLE,
                         reason=spec.not_applicable_reason or f"Not applicable because not ({spec.applies_when.describe()})"
                         if spec.applies_when else "Not applicable",
                         source_refs=profile.refs(*keys))
        return _base(spec, page, keys=keys, state=ProvenanceState.HUMAN_REQUIRED, reason=spec.human_required,
                     source_refs=profile.refs(*keys))

    # conflicts in any referenced key win over everything else: never resolved silently
    for k in keys:
        fv = profile.get(k)
        if fv is not None and fv.conflict is not None:
            return _base(spec, page, keys=keys, state=ProvenanceState.CONFLICT,
                         reason=f"Unresolved conflict on {k}: {fv.conflict.message}",
                         source_refs=[cv.source for cv in fv.conflict.values])

    if spec.applies_when is not None:
        applies = spec.applies_when.evaluate(profile)
        if applies is False:
            return _base(spec, page, keys=keys, state=ProvenanceState.NOT_APPLICABLE,
                         value=False if spec.kind == "checkbox" else None,
                         reason=spec.not_applicable_reason or f"Not applicable: {spec.applies_when.describe()} is false",
                         source_refs=profile.refs(*spec.applies_when.referenced_keys()))
        if applies is None:
            return _base(spec, page, keys=keys, state=ProvenanceState.MISSING,
                         reason="Cannot decide applicability: "
                         f"{', '.join(spec.applies_when.referenced_keys())} not provided",
                         source_refs=profile.refs(*keys))

    if spec.constant is not None:
        rule_ref = SourceReference(kind="rule", document=mapping.edition_id, label=spec.constant_rule,
                                   reliability="approved_rule")
        return _base(spec, page, keys=keys, state=ProvenanceState.CONSTANT, value=spec.constant,
                     display_value=spec.constant, reason=spec.constant_rule, source_refs=[rule_ref],
                     transformation=Transformation(type="constant", original=None, applied=spec.constant))

    if spec.derive is not None:
        result = spec.derive.evaluate(profile)
        refs = profile.refs(*keys)
        if result is None:
            required = spec.required or any(_key_required(mapping, k) for k in spec.derive.referenced_keys())
            return _base(spec, page, keys=keys,
                         state=ProvenanceState.MISSING if required else ProvenanceState.NOT_APPLICABLE,
                         value=False, source_refs=refs,
                         reason=f"{', '.join(spec.derive.referenced_keys())} not provided"
                         + ("" if required else " (optional)"))
        conds = [spec.derive.describe()] + ([spec.applies_when.describe()] if spec.applies_when else [])
        return _base(spec, page, keys=keys, state=ProvenanceState.DERIVED, value=bool(result),
                     display_value="checked" if result else "unchecked", source_refs=refs,
                     derivation=("Checked because " if result else "Left unchecked because not ")
                     + " and ".join(conds) + f" ({', '.join(r.ref for r in refs)})")

    assert spec.source is not None
    fv = profile.get(spec.source)
    if fv is None:
        raise FormPilotError("MAPPING_SCHEMA", f"{spec.id}: source key {spec.source!r} is not in the intake schema")
    if not fv.present:
        required = spec.required or _key_required(mapping, spec.source)
        return _base(spec, page, keys=keys,
                     state=ProvenanceState.MISSING if required else ProvenanceState.NOT_APPLICABLE,
                     source_refs=fv.sources,
                     reason=(f"Required value {spec.source} is blank" if required
                             else f"Optional value {spec.source} not provided in intake"))

    original = fv.value
    if spec.kind == "radio":
        assert spec.options is not None
        lookup = str(original).lower() if isinstance(original, bool) else str(original)
        export = spec.options.get(lookup)
        if export is None:
            return _base(spec, page, keys=keys, state=ProvenanceState.MISSING, source_refs=fv.sources,
                         reason=f"Value {original!r} has no matching option on the form")
        return _base(spec, page, keys=keys, state=ProvenanceState.TRANSFORMED, value=export,
                     display_value="Yes" if original is True else "No" if original is False else str(original),
                     source_refs=fv.sources + fv.corroborated_by, confidence=fv.confidence,
                     transformation=Transformation(type="option_export", original=original, applied=export))

    fn = TRANSFORMS.get(spec.transform)
    if fn is None:
        raise FormPilotError("MAPPING_SCHEMA", f"{spec.id}: unknown transform {spec.transform!r}")
    applied = fn(original)
    applied_s = None if applied is None else str(applied)
    state = ProvenanceState.DIRECT if applied_s == str(original) else ProvenanceState.TRANSFORMED
    return _base(spec, page, keys=keys, state=state, value=applied_s, display_value=applied_s,
                 source_refs=fv.sources + fv.corroborated_by, confidence=fv.confidence,
                 transformation=Transformation(type="direct_mapping" if state is ProvenanceState.DIRECT
                                               else spec.transform, original=original, applied=applied_s))
