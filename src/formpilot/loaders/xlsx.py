"""Safe Excel intake loader.

Security boundary (see docs/THREAT_MODEL.md):
* only ``.xlsx`` (never ``.xlsm``/``.xlsb``/``.xls``); macro parts, ActiveX and OLE
  embeddings are rejected by inspecting the zip container *before* openpyxl parses it;
* byte-size, uncompressed-size (zip bomb), sheet-count and row-count limits;
* formulas in value cells are rejected (a value must be data, not a computation);
* openpyxl never executes macros; external links are not loaded;
* unknown / duplicate keys and missing sheets are structural errors.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string
from pydantic import BaseModel, ConfigDict

from formpilot.config import safe_load_yaml
from formpilot.errors import FormPilotError
from formpilot.loaders.types import KeySpec, parse_value
from formpilot.models import Scalar


class Layout(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    header_row: int
    label_column: str
    value_column: str
    source_column: str
    key_column: str


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    max_bytes: int
    max_uncompressed_bytes: int
    max_sheets: int
    max_rows_per_sheet: int


class IntakeSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: int
    layout: Layout
    limits: Limits
    required_sheets: list[str]
    sheets: dict[str, list[KeySpec]]

    def specs(self) -> dict[str, KeySpec]:
        return {s.key: s for rows in self.sheets.values() for s in rows}

    def sheet_of(self, key: str) -> str:
        for sheet, rows in self.sheets.items():
            if any(r.key == key for r in rows):
                return sheet
        raise KeyError(key)

    def sensitive_keys(self) -> frozenset[str]:
        return frozenset(s.key for s in self.specs().values() if s.sensitive)


def load_intake_schema(path: Path) -> IntakeSchema:
    return IntakeSchema.model_validate(safe_load_yaml(path))


@dataclass(frozen=True)
class RawValue:
    key: str
    value: Scalar
    raw: str | None
    sheet: str
    cell: str
    label: str
    source_note: str | None
    parse_error: str | None


@dataclass
class IntakeData:
    file_name: str
    values: dict[str, RawValue] = field(default_factory=dict)


_FORBIDDEN_PARTS = ("vbaproject.bin", "activex", "embeddings/", "vbadata.xml")


def _check_container(path: Path, limits: Limits) -> None:
    if path.suffix.lower() != ".xlsx":
        raise FormPilotError("INPUT_REJECTED", f"{path.name}: only .xlsx workbooks are accepted (got {path.suffix})")
    if path.is_symlink():
        raise FormPilotError("INPUT_REJECTED", f"{path.name}: symlinked inputs are not accepted")
    size = path.stat().st_size
    if size > limits.max_bytes:
        raise FormPilotError("INPUT_TOO_LARGE", f"{path.name}: {size} bytes exceeds limit of {limits.max_bytes}")
    if not zipfile.is_zipfile(path):
        raise FormPilotError("INPUT_REJECTED", f"{path.name}: not a valid .xlsx (zip) container")
    with zipfile.ZipFile(path) as zf:
        total = 0
        for info in zf.infolist():
            total += info.file_size
            lname = info.filename.lower()
            if any(part in lname for part in _FORBIDDEN_PARTS):
                raise FormPilotError("MACRO_CONTENT_REJECTED",
                                     f"{path.name}: contains macro/embedded content ({info.filename})")
        if total > limits.max_uncompressed_bytes:
            raise FormPilotError("INPUT_TOO_LARGE", f"{path.name}: uncompressed size {total} exceeds limit")
        try:
            ctypes = zf.read("[Content_Types].xml").decode("utf-8", "replace").lower()
        except KeyError as exc:
            raise FormPilotError("INPUT_REJECTED", f"{path.name}: missing [Content_Types].xml") from exc
        if "macroenabled" in ctypes or "vbaproject" in ctypes:
            raise FormPilotError("MACRO_CONTENT_REJECTED", f"{path.name}: declares macro-enabled content types")


def load_intake(path: Path, schema: IntakeSchema) -> IntakeData:
    _check_container(path, schema.limits)
    specs = schema.specs()
    lay = schema.layout
    col = {name: column_index_from_string(getattr(lay, f"{name}_column")) for name in ("label", "value", "source", "key")}
    wb = load_workbook(path, read_only=True, data_only=False, keep_vba=False, keep_links=False)
    try:
        if len(wb.sheetnames) > schema.limits.max_sheets:
            raise FormPilotError("INPUT_REJECTED", f"{path.name}: {len(wb.sheetnames)} sheets exceeds limit")
        missing = [s for s in schema.required_sheets if s not in wb.sheetnames]
        if missing:
            raise FormPilotError("INTAKE_STRUCTURE", f"{path.name}: missing required sheet(s): {', '.join(missing)}")
        data = IntakeData(file_name=path.name)
        for sheet_name in wb.sheetnames:
            if sheet_name not in schema.sheets:
                continue  # informational sheets (e.g. README) are ignored but still part of the input hash
            ws = wb[sheet_name]
            for r_idx, row in enumerate(ws.iter_rows(min_row=lay.header_row + 1), start=lay.header_row + 1):
                if r_idx - lay.header_row > schema.limits.max_rows_per_sheet:
                    raise FormPilotError("INPUT_REJECTED", f"{sheet_name}: more than "
                                         f"{schema.limits.max_rows_per_sheet} rows")
                cells = {c.column: c for c in row if getattr(c, "column", None) is not None}
                key_cell = cells.get(col["key"])
                key = str(key_cell.value).strip() if key_cell is not None and key_cell.value is not None else ""
                if not key:
                    continue
                ref = f"{sheet_name}!{lay.value_column}{r_idx}"
                spec = specs.get(key)
                if spec is None or schema.sheet_of(key) != sheet_name:
                    raise FormPilotError("UNKNOWN_INTAKE_KEY", f"{ref}: key {key!r} is not defined for sheet "
                                         f"{sheet_name} in schemas/intake.schema.yaml")
                if key in data.values:
                    raise FormPilotError("DUPLICATE_INTAKE_KEY", f"{ref}: key {key!r} also at {data.values[key].sheet}!"
                                         f"{data.values[key].cell}")
                vcell = cells.get(col["value"])
                for c in (vcell, cells.get(col["source"])):
                    if c is not None and getattr(c, "data_type", None) == "f":
                        raise FormPilotError("FORMULA_NOT_ALLOWED", f"{sheet_name}!{c.coordinate}: formulas are not "
                                             "accepted in intake cells; enter the literal value")
                raw = vcell.value if vcell is not None else None
                value, err = parse_value(spec, raw)
                label_cell = cells.get(col["label"])
                src_cell = cells.get(col["source"])
                data.values[key] = RawValue(
                    key=key, value=value, raw=None if raw is None else str(raw), sheet=sheet_name,
                    cell=f"{lay.value_column}{r_idx}",
                    label=str(label_cell.value) if label_cell is not None and label_cell.value else spec.label,
                    source_note=str(src_cell.value) if src_cell is not None and src_cell.value else None,
                    parse_error=err)
        return data
    finally:
        wb.close()
