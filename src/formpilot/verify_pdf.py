"""Three independent levels of verification of a filled PDF.

Level 1  dictionary readback   every field's /V is exactly what was approved (and blanks stay blank)
Level 2  appearance streams    every widget has an appearance that actually carries the value
Level 3  visual, per renderer  (a) field-region diff vs the blank form: filled regions change, others don't
                               (b) full-page diff with every field rect masked: must be ~zero, which catches
                                   layout/font/overlay damage anywhere else on the page

A correct /V does not prove the value is visible, and a visible value does not prove /V is right,
so all three must pass.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np
from pypdf import PdfReader
from pypdf.generic import DictionaryObject

from formpilot.models import FieldRecord
from formpilot.pdf_utils import Inventory, _qualified_name
from formpilot.progress import Progress, stage
from formpilot.render import SCALE, Gray, Renderer

PIXEL_DELTA = 40  # grey-level difference that counts as "changed"
MIN_FILLED_PX = 8  # a filled region must change at least this many pixels
MAX_EMPTY_PX = 3  # an untouched region may differ by antialiasing noise only
MAX_OUTSIDE_RATIO = 1e-4  # share of page pixels allowed to change outside field rects


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


_STRING = re.compile(rb"\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]*>")
_ESCAPES = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\"}


def shown_text(stream: bytes) -> str:
    """Concatenate every string operand drawn in a content stream (Tj, TJ, ', ").

    Comb fields (e.g. the official I-90's A-Number) draw one character per operator, so the value
    never appears as one literal; we reassemble it instead of searching for it.
    """
    out = bytearray()
    for m in _STRING.finditer(stream):
        tok = m.group()
        if tok.startswith(b"<"):
            hexs = re.sub(rb"\s", b"", tok[1:-1])
            out += bytes.fromhex((hexs + b"0" * (len(hexs) % 2)).decode())
            continue
        body, i = tok[1:-1], 0
        while i < len(body):
            c = body[i:i + 1]
            if c == b"\\" and i + 1 < len(body):
                nxt = body[i + 1:i + 2]
                octal = re.match(rb"[0-7]{1,3}", body[i + 1:i + 4])
                if octal:
                    out.append(int(octal.group(), 8) & 0xFF)
                    i += 1 + len(octal.group())
                    continue
                out += _ESCAPES.get(nxt, nxt)
                i += 2
                continue
            out += c
            i += 1
    return out.decode("latin-1")


def level1(filled: Path, expected: dict[str, str], records: list[FieldRecord]) -> dict[str, Any]:
    fields = PdfReader(filled).get_fields() or {}
    failures = []
    for name, want in expected.items():
        got = fields.get(name, {}).get("/V")
        if str(got) != want:
            failures.append(f"{name}: expected {want!r}, found {got!r}")
    for r in records:
        if r.pdf_field in expected:
            continue
        got = fields.get(r.pdf_field, {}).get("/V")
        if got not in (None, "", "/Off"):
            failures.append(f"{r.pdf_field} ({r.state.value}) should be blank but has {got!r}")
    return {"ok": not failures, "checked": len(expected) + sum(r.pdf_field not in expected for r in records),
            "failures": failures}


def level2(filled: Path, expected: dict[str, str], inv: Inventory) -> dict[str, Any]:
    reader = PdfReader(filled)
    seen: dict[str, list[DictionaryObject]] = {}
    for page in reader.pages:
        for annot in page.get("/Annots", []) or []:
            a = annot.get_object()
            if a.get("/Subtype") != "/Widget":
                continue
            node = a if "/T" in a else a["/Parent"].get_object()
            seen.setdefault(_qualified_name(node), []).append(a)
    failures = []
    widgets_checked = 0
    for name, want in expected.items():
        f = inv.fields[name]
        ws = seen.get(name, [])
        if len(ws) != len(f.widgets):
            failures.append(f"{name}: expected {len(f.widgets)} widgets, found {len(ws)}")
        if f.field_type in {"/Tx", "/Ch"}:
            shown = f.options.get(want, want) if f.field_type == "/Ch" else want  # choices draw their display text
            for i, w in enumerate(ws):
                widgets_checked += 1
                ap = w.get("/AP")
                n = ap.get("/N") if ap is not None else None
                data = n.get_object().get_data() if n is not None and hasattr(n.get_object(), "get_data") else b""
                if not data:
                    failures.append(f"{name} widget {i + 1}: no appearance stream")
                elif shown_text(data) != shown:
                    failures.append(f"{name} widget {i + 1}: appearance stream does not contain the value")
        else:
            on = [w for w in ws if str(w.get("/AS")) == want]
            for w in ws:
                widgets_checked += 1
                ap = cast(DictionaryObject, w["/AP"].get_object()) if "/AP" in w else None
                states = {str(k) for k in cast(DictionaryObject, ap["/N"].get_object())} if ap is not None else set()
                if str(w.get("/AS")) not in states | {"/Off"}:
                    failures.append(f"{name}: /AS {w.get('/AS')} has no appearance")
            if len(on) != 1:
                failures.append(f"{name}: expected exactly one widget in state {want}, found {len(on)}")
    return {"ok": not failures, "widgets_checked": widgets_checked, "failures": failures}


def _rect_px(rect: tuple[float, float, float, float], height: int) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = rect
    return (max(int(x0 * SCALE), 0), max(int(height - y1 * SCALE), 0), int(x1 * SCALE) + 1, int(height - y0 * SCALE) + 1)


def level3_one(blank: list[Gray], filled: list[Gray], inv: Inventory, expected: dict[str, str]) -> dict[str, Any]:
    if len(blank) != len(filled):
        return {"ok": False, "failures": [f"page count changed: {len(blank)} -> {len(filled)}"]}
    failures: list[str] = []
    pages = []
    regions = {"filled_regions_checked": 0, "empty_regions_checked": 0}
    for pno, (b, f) in enumerate(zip(blank, filled, strict=True), start=1):
        if b.shape != f.shape:
            failures.append(f"page {pno}: size changed {b.shape} -> {f.shape}")
            continue
        changed = np.abs(b.astype(np.int16) - f.astype(np.int16)) > PIXEL_DELTA
        mask = np.zeros_like(changed)
        for name, fld in inv.fields.items():
            for w in fld.widgets:
                if w.page != pno:
                    continue
                x0, y0, x1, y1 = _rect_px(w.rect, b.shape[0])
                n = int(changed[y0:y1, x0:x1].sum())
                mask[max(y0 - 2, 0):y1 + 2, max(x0 - 2, 0):x1 + 2] = True
                # a radio group has one widget per option: only the selected option's widget should change
                should_change = name in expected and (not fld.is_radio or expected[name] in w.states)
                if should_change:
                    regions["filled_regions_checked"] += 1
                    if n < MIN_FILLED_PX:
                        failures.append(f"{name} (page {pno}): value not visible ({n} px changed)")
                else:
                    regions["empty_regions_checked"] += 1
                    if n > MAX_EMPTY_PX:
                        failures.append(f"{name} (page {pno}): should be untouched but {n} px changed")
        outside = int((changed & ~mask).sum())
        ratio = outside / changed.size
        pages.append({"page": pno, "changed_px_outside_fields": outside, "ratio": round(ratio, 8)})
        if ratio > MAX_OUTSIDE_RATIO:
            failures.append(f"page {pno}: {outside} px changed outside field areas (layout damage?)")
    return {"ok": not failures, "pages": pages, **regions, "failures": failures}


def verify(blank_pdf: Path, filled_pdf: Path, expected: dict[str, str], records: list[FieldRecord],
           inv: Inventory, renderers: dict[str, Renderer], progress: Progress | None = None) -> dict[str, Any]:
    with stage(progress, "verify_l1") as s:
        l1 = level1(filled_pdf, expected, records)
        s.update(ok=l1["ok"], checked=l1["checked"], failures=len(l1["failures"]))
    with stage(progress, "verify_l2") as s:
        l2 = level2(filled_pdf, expected, inv)
        s.update(ok=l2["ok"], widgets=l2["widgets_checked"], failures=len(l2["failures"]))
    l3: dict[str, Any] = {}
    renders: dict[str, list[Gray]] = {}
    for rname, fn in renderers.items():
        with stage(progress, f"verify_l3_{rname}") as s:
            try:
                b, f = fn(blank_pdf), fn(filled_pdf)
                renders[rname] = f
                l3[rname] = level3_one(b, f, inv, expected)
            except Exception as exc:  # a renderer crash is a verification failure, not a pipeline crash
                l3[rname] = {"ok": False, "failures": [f"renderer error: {type(exc).__name__}: {exc}"]}
            s.update(ok=l3[rname]["ok"], filled=l3[rname].get("filled_regions_checked", 0),
                     outside_px=sum(p["changed_px_outside_fields"] for p in l3[rname].get("pages", [])))
    if len(renderers) < 2:
        l3["_independence"] = {"ok": False, "failures": ["fewer than two independent renderers available"]}
    ok = l1["ok"] and l2["ok"] and all(v["ok"] for v in l3.values())
    return {"ok": ok, "level1_dictionary": l1, "level2_appearance": l2, "level3_visual": l3,
            "renderers": sorted(renderers), "_renders": renders}
