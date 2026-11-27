"""PDF inspection and filling (strategy decided by the Phase 0 spike, docs/PDF_COMPATIBILITY.md).

Fill strategy:
* the original blank PDF is never modified; output is written to a caller-supplied path
  (always inside a staging directory);
* pypdf ``update_page_form_field_values(auto_regenerate=False)`` writes ``/V`` and generates an
  appearance stream for every widget of every text field (including multi-widget fields);
  button fields get ``/V`` on the field and ``/AS`` on each widget;
* ``/NeedAppearances`` stays false so viewers display the appearance streams we verify;
* for hybrid AcroForm+XFA files the ``/XFA`` packet is removed from the *output copy*, because
  XFA-aware viewers would otherwise show the (unfilled) XFA datasets instead of our values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from pypdf import PdfReader, PdfWriter
from pypdf.generic import BooleanObject, DictionaryObject, NameObject

from formpilot.errors import FormPilotError
from formpilot.models import FieldRecord

SUPPORTED_TYPES = {"/Tx": "text", "/Btn": "button"}


@dataclass
class Widget:
    page: int
    rect: tuple[float, float, float, float]
    states: list[str]


@dataclass
class PdfField:
    name: str
    field_type: str  # /Tx /Btn /Ch /Sig
    read_only: bool
    is_radio: bool
    is_checkbox: bool
    widgets: list[Widget] = field(default_factory=list)

    @property
    def export_values(self) -> list[str]:
        return sorted({s for w in self.widgets for s in w.states if s != "/Off"})

    @property
    def pages(self) -> list[int]:
        return sorted({w.page for w in self.widgets})


@dataclass
class Inventory:
    page_count: int
    has_acroform: bool
    has_xfa: bool
    fields: dict[str, PdfField]
    duplicate_names: list[str]
    page_sizes: dict[int, tuple[float, float]] = field(default_factory=dict)

    @property
    def classification(self) -> str:
        if self.has_xfa and not self.fields:
            return "dynamic-xfa"
        if self.has_xfa:
            return "hybrid"
        return "acroform" if self.fields else "none"

    def first_page(self) -> dict[str, int]:
        return {n: f.pages[0] for n, f in self.fields.items() if f.widgets}

    def to_json(self) -> dict[str, Any]:
        return {
            "page_count": self.page_count, "classification": self.classification, "has_xfa": self.has_xfa,
            "field_count": len(self.fields), "duplicate_names": self.duplicate_names,
            "fields": {n: {"type": f.field_type, "read_only": f.read_only, "radio": f.is_radio,
                           "checkbox": f.is_checkbox, "export_values": f.export_values,
                           "widgets": [{"page": w.page, "rect": list(w.rect)} for w in f.widgets]}
                       for n, f in sorted(self.fields.items())},
        }


def _qualified_name(node: DictionaryObject) -> str:
    parts: list[str] = []
    n: DictionaryObject | None = node
    while n is not None:
        if "/T" in n:
            parts.append(str(n["/T"]))
        parent = n.get("/Parent")
        n = parent.get_object() if parent is not None else None
    return ".".join(reversed(parts))


def _inherited(node: DictionaryObject, key: str) -> Any:
    n: DictionaryObject | None = node
    while n is not None:
        if key in n:
            return n[key]
        parent = n.get("/Parent")
        n = parent.get_object() if parent is not None else None
    return None


def inspect_pdf(path: Path) -> Inventory:
    reader = PdfReader(path)
    root = cast(DictionaryObject, reader.trailer["/Root"])
    acro = root.get("/AcroForm")
    acro = acro.get_object() if acro is not None else None
    fields: dict[str, PdfField] = {}
    terminal_ids: dict[str, set[int]] = {}
    for pno, page in enumerate(reader.pages, start=1):
        for annot in page.get("/Annots", []) or []:
            a = annot.get_object()
            if a.get("/Subtype") != "/Widget":
                continue
            node = a if "/T" in a else a["/Parent"].get_object()
            name = _qualified_name(node)
            ft = str(_inherited(node, "/FT"))
            flags = int(_inherited(node, "/Ff") or 0)
            ap = a.get("/AP")
            n = ap.get("/N") if ap is not None else None
            states = sorted(str(k) for k in n) if n is not None and not hasattr(n.get_object(), "get_data") \
                else []
            f = fields.setdefault(name, PdfField(
                name=name, field_type=ft, read_only=bool(flags & 1), is_radio=ft == "/Btn" and bool(flags & (1 << 15)),
                is_checkbox=ft == "/Btn" and not (flags & (1 << 15)) and not (flags & (1 << 16))))
            terminal_ids.setdefault(name, set()).add(id(node))
            rect = tuple(round(float(v), 2) for v in a["/Rect"])
            f.widgets.append(Widget(page=pno, rect=(rect[0], rect[1], rect[2], rect[3]), states=states))
    dupes = sorted(n for n, ids in terminal_ids.items() if len(ids) > 1 and not fields[n].is_radio)
    sizes = {i: (float(p.mediabox.width), float(p.mediabox.height)) for i, p in enumerate(reader.pages, start=1)}
    return Inventory(page_count=len(reader.pages), has_acroform=acro is not None,
                     has_xfa=bool(acro is not None and "/XFA" in acro), fields=fields, duplicate_names=dupes,
                     page_sizes=sizes)


def pdf_values(records: list[FieldRecord]) -> dict[str, str]:
    """Translate records into pypdf field values. Only records that write something are included."""
    values: dict[str, str] = {}
    for r in records:
        if not r.writes_value:
            continue
        if r.kind == "checkbox":
            values[r.pdf_field] = "/Yes"
        elif r.kind == "radio" or r.kind == "text":
            values[r.pdf_field] = str(r.value)
    return values


def resolve_checkbox_exports(values: dict[str, str], inv: Inventory) -> dict[str, str]:
    """Checkbox 'on' export names differ between PDFs (/Yes, /On, /1 ...): use the real one."""
    out = dict(values)
    for name, v in values.items():
        f = inv.fields.get(name)
        if f is None:
            raise FormPilotError("FIELD_NOT_IN_PDF", f"{name} is not a field in the form PDF")
        if f.is_checkbox and v == "/Yes":
            exports = f.export_values
            if len(exports) != 1:
                raise FormPilotError("UNSUPPORTED_FIELD", f"{name}: checkbox has {len(exports)} on-states")
            out[name] = exports[0]
        elif f.is_radio and v not in f.export_values:
            raise FormPilotError("UNSUPPORTED_FIELD", f"{name}: {v} is not an export value ({f.export_values})")
        elif f.field_type not in SUPPORTED_TYPES or f.read_only:
            raise FormPilotError("UNSUPPORTED_FIELD", f"{name}: {f.field_type}{' read-only' if f.read_only else ''} "
                                 "fields are not filled")
    return out


def fill_pdf(blank: Path, out: Path, values: dict[str, str], *, strip_xfa: bool) -> None:
    if out.resolve() == blank.resolve():
        raise FormPilotError("REFUSED", "refusing to overwrite the original blank form")
    writer = PdfWriter(clone_from=PdfReader(blank))
    remaining = set(values)
    for page in writer.pages:
        names_on_page = set()
        for annot in page.get("/Annots", []) or []:
            a = annot.get_object()
            node = a if "/T" in a else (a["/Parent"].get_object() if "/Parent" in a else a)
            names_on_page.add(_qualified_name(node))
        page_values = {k: v for k, v in values.items() if k in names_on_page}
        if page_values:
            writer.update_page_form_field_values(page, page_values, auto_regenerate=False)
            remaining -= set(page_values)
    if remaining:
        raise FormPilotError("FIELD_NOT_IN_PDF", f"fields not found on any page: {sorted(remaining)}")
    acro = cast(DictionaryObject, writer._root_object["/AcroForm"].get_object())
    acro[NameObject("/NeedAppearances")] = BooleanObject(False)
    if strip_xfa and "/XFA" in acro:
        del acro[NameObject("/XFA")]
    writer.add_metadata({"/Subject": "Generated by FormPilot from an approved review package (fictional demo data)"})
    with out.open("wb") as fh:
        writer.write(fh)
