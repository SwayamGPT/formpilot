"""Phase 0 PDF compatibility spike.

Answers, for ANY candidate form PDF (fixture or official edition):
  1. AcroForm, XFA, or hybrid?  Dynamic XFA (no AcroForm widgets) is a no-go for pypdf.
  2. Are fields programmatically fillable (types, widgets, read-only flags, duplicates)?
  3. Do checkboxes / radios expose usable export values?
  4. After filling one text, one checkbox, one radio (and one multi-widget field if present),
     do the values (a) read back from the field dictionary, (b) have appearance streams, and
     (c) visibly render in two independent renderers (PDFium and Poppler)?
  5. Is the rest of the page undamaged (full-page diff with all field rects masked)?

The original PDF is never modified; output goes to a scratch directory.

Usage: python spike/pdf_spike.py <form.pdf> <workdir> [--strip-xfa] [--json findings.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pypdfium2 as pdfium
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject

SCALE = 2.0  # 144 dpi


def inventory(reader: PdfReader) -> dict[str, Any]:
    root = reader.trailer["/Root"]
    acro = root.get("/AcroForm")
    acro = acro.get_object() if acro is not None else None
    has_xfa = bool(acro is not None and "/XFA" in acro)
    widgets: dict[str, list[dict[str, Any]]] = {}
    for pno, page in enumerate(reader.pages, start=1):
        for annot in page.get("/Annots", []) or []:
            a = annot.get_object()
            if a.get("/Subtype") != "/Widget":
                continue
            node = a if "/T" in a else a["/Parent"].get_object()
            names = []
            n = node
            while n is not None:
                if "/T" in n:
                    names.append(str(n["/T"]))
                n = n.get("/Parent").get_object() if n.get("/Parent") is not None else None
            fq = ".".join(reversed(names))
            ft = node.get("/FT") or (node.get("/Parent").get_object().get("/FT") if node.get("/Parent") else None)
            ap = a.get("/AP")
            states = sorted(str(k) for k in ap["/N"].keys()) if ap and "/N" in ap and hasattr(ap["/N"], "keys") \
                and not hasattr(ap["/N"], "get_data") else []
            flags = int(node.get("/Ff", 0))
            widgets.setdefault(fq, []).append({
                "page": pno, "rect": [round(float(v), 2) for v in a["/Rect"]], "type": str(ft),
                "states": states, "read_only": bool(flags & 1), "radio": bool(flags & (1 << 15)),
            })
    types: dict[str, int] = {}
    for ws in widgets.values():
        types[ws[0]["type"]] = types.get(ws[0]["type"], 0) + 1
    return {
        "pages": len(reader.pages),
        "acroform": acro is not None,
        "xfa": has_xfa,
        "classification": ("hybrid AcroForm+XFA" if acro is not None and has_xfa and widgets
                           else "dynamic XFA (no AcroForm widgets) - NO-GO" if has_xfa and not widgets
                           else "AcroForm" if widgets else "no form"),
        "field_count": len(widgets),
        "types": types,
        "multi_widget_fields": sorted(k for k, v in widgets.items() if len(v) > 1),
        "read_only_fields": sorted(k for k, v in widgets.items() if v[0]["read_only"]),
        "fields": widgets,
    }


def fill(src: Path, dst: Path, values: dict[str, str], strip_xfa: bool) -> None:
    writer = PdfWriter(clone_from=PdfReader(src))
    for page in writer.pages:
        writer.update_page_form_field_values(page, values, auto_regenerate=False)
    acro = writer._root_object["/AcroForm"]
    if strip_xfa and "/XFA" in acro:
        del acro[NameObject("/XFA")]
    writer.write(dst)


def render_pdfium(path: Path) -> list[Image.Image]:
    doc = pdfium.PdfDocument(str(path))
    doc.init_forms()
    out = [doc[i].render(scale=SCALE, may_draw_forms=True).to_pil().convert("L") for i in range(len(doc))]
    doc.close()
    return out


def render_poppler(path: Path) -> list[Image.Image]:
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["pdftoppm", "-r", str(int(72 * SCALE)), "-gray", "-png", str(path), f"{td}/p"], check=True)
        files = sorted(Path(td).glob("p-*.png"), key=lambda p: int(p.stem.split("-")[1]))
        return [Image.open(f).convert("L").copy() for f in files]


def px_rect(rect: list[float], page_h_px: int) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = rect
    return (int(x0 * SCALE), int(page_h_px - y1 * SCALE), int(x1 * SCALE) + 1, int(page_h_px - y0 * SCALE) + 1)


def diff(blank: list[Image.Image], filled: list[Image.Image], inv: dict[str, Any], targets: set[str]) -> dict[str, Any]:
    field_results: dict[str, Any] = {}
    page_results = []
    for pno, (b, f) in enumerate(zip(blank, filled), start=1):
        a, c = np.asarray(b, dtype=np.int16), np.asarray(f, dtype=np.int16)
        changed = np.abs(a - c) > 40
        mask = np.zeros_like(changed)
        for name, ws in inv["fields"].items():
            for w in ws:
                if w["page"] != pno:
                    continue
                x0, y0, x1, y1 = px_rect(w["rect"], a.shape[0])
                region = changed[max(y0, 0):y1, max(x0, 0):x1]
                mask[max(y0 - 2, 0):y1 + 2, max(x0 - 2, 0):x1 + 2] = True
                key = f"{name}@p{pno}"
                field_results[key] = {"changed_px": int(region.sum()), "expected_change": name in targets}
        outside = int((changed & ~mask).sum())
        page_results.append({"page": pno, "changed_px_outside_fields": outside,
                             "ratio": round(outside / changed.size, 7)})
    bad_fields = [k for k, v in field_results.items()
                  if (v["expected_change"] and v["changed_px"] < 15) or (not v["expected_change"] and v["changed_px"] > 3)]
    return {"pages": page_results, "fields_with_unexpected_result": bad_fields,
            "filled_field_pixels": {k: v["changed_px"] for k, v in field_results.items() if v["expected_change"]},
            "ok": not bad_fields and all(p["ratio"] <= 1e-4 for p in page_results)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", type=Path)
    ap.add_argument("workdir", type=Path)
    ap.add_argument("--strip-xfa", action="store_true")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    args.workdir.mkdir(parents=True, exist_ok=True)
    original_sha = hashlib.sha256(args.pdf.read_bytes()).hexdigest()

    inv = inventory(PdfReader(args.pdf))
    fields = inv["fields"]
    pick = lambda pred: next((k for k, v in sorted(fields.items()) if pred(v)), None)  # noqa: E731
    text = pick(lambda v: v[0]["type"] == "/Tx" and not v[0]["read_only"] and len(v) == 1)
    check = pick(lambda v: v[0]["type"] == "/Btn" and not v[0]["radio"] and len(v) == 1)
    radio = pick(lambda v: v[0]["type"] == "/Btn" and v[0]["radio"])
    multi = next((k for k in inv["multi_widget_fields"] if fields[k][0]["type"] == "/Tx"), None)
    on = lambda v: next(s for w in v for s in w["states"] if s != "/Off")  # noqa: E731
    values: dict[str, str] = {}
    if text:
        values[text] = "Fictitia"
    if check:
        values[check] = on(fields[check])
    if radio:
        values[radio] = [s for w in fields[radio] for s in w["states"] if s != "/Off"][-1]
    if multi:
        values[multi] = "A000123456"

    out = args.workdir / ("filled-stripped.pdf" if args.strip_xfa else "filled.pdf")
    fill(args.pdf, out, values, args.strip_xfa)

    rd = PdfReader(out)
    got = {k: str(v.get("/V")) for k, v in (rd.get_fields() or {}).items() if k in values}
    readback_ok = all(got.get(k) == v for k, v in values.items())
    ap_ok: dict[str, bool] = {}
    for page in rd.pages:
        for annot in page.get("/Annots", []) or []:
            a = annot.get_object()
            if a.get("/Subtype") != "/Widget":
                continue
            node = a if "/T" in a else a["/Parent"].get_object()
            parts, n = [], node
            while n is not None:  # fully qualified name (official forms nest fields: form1[0].#subform[0]...)
                if "/T" in n:
                    parts.append(str(n["/T"]))
                n = n["/Parent"].get_object() if n.get("/Parent") is not None else None
            name = ".".join(reversed(parts))
            if name not in values:
                continue
            n = a.get("/AP", {}).get("/N")
            if n is None:
                ap_ok[name] = False
            elif hasattr(n, "get_data"):
                # comb fields draw one character per Tj: reassemble every drawn string before comparing
                drawn = b"".join(re.findall(rb"\(((?:\\.|[^\\)])*)\)", n.get_object().get_data()))
                ap_ok[name] = ap_ok.get(name, True) and drawn == values[name].encode()
            elif str(a.get("/AS")) == values[name]:
                ap_ok[name] = True
            else:
                ap_ok.setdefault(name, False)

    targets = set(values)
    renders = {}
    for rname, fn in (("pdfium", render_pdfium), ("poppler", render_poppler)):
        renders[rname] = diff(fn(args.pdf), fn(out), inv, targets)

    findings = {
        "input": str(args.pdf), "input_sha256": original_sha,
        "input_unchanged": hashlib.sha256(args.pdf.read_bytes()).hexdigest() == original_sha,
        "strip_xfa": args.strip_xfa,
        "inventory": {k: v for k, v in inv.items() if k != "fields"},
        "button_export_values": {k: sorted({s for w in v for s in w["states"]}) for k, v in fields.items()
                                 if v[0]["type"] == "/Btn"},
        "filled_values": values,
        "level1_dictionary_readback": {"ok": readback_ok, "values": got},
        "level2_appearance_streams": {"ok": all(ap_ok.get(k) for k in values), "per_field": ap_ok},
        "level3_visual": renders,
        "pypdf": __import__("pypdf").__version__, "pdfium": pdfium.version.PDFIUM_INFO.version
        if hasattr(pdfium.version, "PDFIUM_INFO") else str(pdfium.V_PDFIUM),
    }
    text_out = json.dumps(findings, indent=2, default=str)
    if args.json:
        args.json.write_text(text_out)
    print(text_out)


if __name__ == "__main__":
    main()
