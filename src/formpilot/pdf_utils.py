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

import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions
from pypdf.generic import BooleanObject, DictionaryObject, NameObject

from formpilot.errors import FormPilotError
from formpilot.models import FieldRecord

SUPPORTED_TYPES = {"/Tx": "text", "/Btn": "button", "/Ch": "choice"}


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
    options: dict[str, str] = field(default_factory=dict)  # choice fields: export value -> displayed text
    max_len: int | None = None
    tooltip: str = ""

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
                           "options": list(f.options), "max_len": f.max_len, "tooltip": f.tooltip,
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
            options: dict[str, str] = {}
            for opt in _inherited(node, "/Opt") or []:
                o = opt.get_object()
                if isinstance(o, list):  # [export, display] pair
                    options[str(o[0].get_object())] = str(o[1].get_object())
                else:
                    options[str(o)] = str(o)
            max_len = _inherited(node, "/MaxLen")
            f = fields.setdefault(name, PdfField(
                name=name, field_type=ft, read_only=bool(flags & 1), is_radio=ft == "/Btn" and bool(flags & (1 << 15)),
                is_checkbox=ft == "/Btn" and not (flags & (1 << 15)) and not (flags & (1 << 16)),
                options=options, max_len=int(max_len) if max_len is not None else None,
                tooltip=" ".join(str(node.get("/TU") or "").split())))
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
        elif r.kind in {"radio", "text", "choice"}:
            values[r.pdf_field] = str(r.value)
    return values


def resolve_checkbox_exports(values: dict[str, str], inv: Inventory,
                             allowed_read_only: frozenset[str] = frozenset()) -> dict[str, str]:
    """Checkbox 'on' export names differ between PDFs (/Yes, /On, /1, '/ APT ' ...): use the real one.

    Read-only fields are refused unless the mapping explicitly approves them (``read_only_ok``): in
    hybrid USCIS forms many fields are locked in the AcroForm layer and unlocked by XFA scripts once the
    triggering box is selected, so the lock alone does not mean the field must stay blank.
    """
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
        elif f.field_type == "/Ch" and v not in f.options:
            raise FormPilotError("UNSUPPORTED_FIELD", f"{name}: {v!r} is not one of the form's options")
        if f.field_type not in SUPPORTED_TYPES or (f.read_only and name not in allowed_read_only):
            raise FormPilotError("UNSUPPORTED_FIELD", f"{name}: {f.field_type}{' read-only' if f.read_only else ''} "
                                 "fields are not filled")
    return out


# PDF permission bits (ISO 32000-1, Table 22; 1-based bit positions)
PERM_MODIFY = 1 << 3  # bit 4: modify contents
PERM_ANNOTATE = 1 << 5  # bit 6: add/modify annotations and fill fields
PERM_FILL_FORMS = 1 << 8  # bit 9: fill in existing form fields


@dataclass(frozen=True)
class FillInfo:
    encrypted: bool
    permissions: int | None  # signed /P value of the original, if encrypted
    xfa_present: bool
    xfa_stripped: bool
    decisions: list[str]

    def to_json(self) -> dict[str, Any]:
        return {"encrypted": self.encrypted, "permissions": self.permissions, "xfa_present": self.xfa_present,
                "xfa_stripped": self.xfa_stripped, "decisions": self.decisions}


def fill_pdf(blank: Path, out: Path, values: dict[str, str], *, strip_xfa: bool) -> FillInfo:
    """Fill a copy of ``blank``. Respects the original's permissions: filling must be permitted; a document
    that forbids modification keeps its XFA packet; an encrypted original produces an output encrypted with
    the same permission flags (empty user password, fresh random owner password that is not stored)."""
    if out.resolve() == blank.resolve():
        raise FormPilotError("REFUSED", "refusing to overwrite the original blank form")
    reader = PdfReader(blank)
    decisions: list[str] = []
    perms: int | None = None
    if reader.is_encrypted:
        enc = cast(DictionaryObject, reader.trailer["/Encrypt"].get_object())
        perms = int(cast(int, enc["/P"]))
        if not perms & (PERM_FILL_FORMS | PERM_ANNOTATE):
            raise FormPilotError("FILL_NOT_PERMITTED", "the form's permissions do not allow filling form fields")
        decisions.append(f"original is encrypted (/P {perms}); form filling is permitted")
    writer = PdfWriter(clone_from=reader)
    remaining = set(values)
    for page in writer.pages:
        names_on_page = set()
        for annot in page.get("/Annots", []) or []:
            a = annot.get_object()
            if a.get("/Subtype") != "/Widget":
                continue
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
    xfa_present = "/XFA" in acro
    stripped = False
    if xfa_present and strip_xfa:
        if perms is not None and not perms & PERM_MODIFY:
            decisions.append("XFA packet kept: the original's permissions do not allow modifying the document, and "
                             "removing /XFA is a structural change (XFA-aware viewers may show the unfilled XFA data)")
        else:
            del acro[NameObject("/XFA")]
            stripped = True
            decisions.append("XFA packet removed from the output copy so XFA-aware viewers show the AcroForm values")
    if perms is not None:
        writer.encrypt(user_password="", owner_password=secrets.token_hex(16),
                       permissions_flag=UserAccessPermissions(perms & 0xFFFFFFFF), algorithm="AES-128")
        decisions.append("output re-encrypted (AES-128) with the original permission flags; owner password not stored")
    else:
        writer.add_metadata({"/Subject": "Generated by FormPilot from an approved review package (fictional demo "
                                         "data)"})
    with out.open("wb") as fh:
        writer.write(fh)
    return FillInfo(encrypted=perms is not None, permissions=perms, xfa_present=xfa_present, xfa_stripped=stripped,
                    decisions=decisions)
