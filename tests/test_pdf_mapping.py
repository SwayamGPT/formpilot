from __future__ import annotations

import io
from pathlib import Path

import pytest
from conftest import AS_OF, evidence, workbook
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from formpilot.integrity import sha256_file
from formpilot.mapping import load_mapping
from formpilot.pdf_utils import fill_pdf, inspect_pdf, pdf_values, resolve_checkbox_exports
from formpilot.render import available_renderers
from formpilot.review_package import build_package
from formpilot.verify_pdf import verify

FORM = "forms/fixture/i-90-fixture.pdf"
MAPPING = ".claude/skills/uscis-i90-fill/mapping/i90_fields.yaml"


def test_manifest_pins_fixture_edition(root: Path) -> None:
    import yaml

    m = yaml.safe_load((root / "forms/manifest.yaml").read_text())
    eds = {e["edition_id"]: e for e in m["forms"][0]["editions"]}
    ed = eds["fixture-2026-11"]
    assert ed["official"] is False
    assert sha256_file(root / ed["file"]) == ed["sha256"] == load_mapping(root / MAPPING).form_sha256
    off = eds["official-2025-01-20"]
    assert off["official"] is True and m["forms"][0]["default_edition"] == "official-2025-01-20"
    assert sha256_file(root / off["file"]) == off["sha256"] == load_mapping(root / off["mapping"]).form_sha256
    assert sha256_file(root / off["instructions"]["file"]) == off["instructions"]["sha256"]


def test_inventory_features(root: Path) -> None:
    inv = inspect_pdf(root / FORM)
    assert inv.classification == "hybrid"
    assert len(inv.fields["Header_ANumber"].widgets) == 3  # one field, three widgets
    assert inv.fields["P5_Line6a_Signature"].field_type == "/Sig"
    assert inv.fields["BarcodeField1"].read_only
    assert inv.fields["P2_Line2a1_LostStolen"].export_values == ["/Yes"]
    assert inv.fields["P1_Line8_Gender"].export_values == ["/F", "/M"] and inv.fields["P1_Line8_Gender"].is_radio
    assert inv.duplicate_names == []


@pytest.fixture
def filled(root: Path, examples: Path, tmp_path: Path):  # type: ignore[no-untyped-def]
    p = build_package(root, workbook(examples), evidence(examples, "exemplar"), as_of=AS_OF)
    inv = inspect_pdf(root / FORM)
    values = resolve_checkbox_exports(pdf_values(p.body.records), inv)
    out = tmp_path / "filled.pdf"
    before = sha256_file(root / FORM)
    fill_pdf(root / FORM, out, values, strip_xfa=True)
    assert sha256_file(root / FORM) == before  # original never modified
    return p, inv, values, out


def test_checkbox_and_radio_export_values(filled) -> None:  # type: ignore[no-untyped-def]
    _p, _inv, values, out = filled
    f = PdfReader(out).get_fields() or {}
    assert values["P2_Line2a1_LostStolen"] == "/Yes" and f["P2_Line2a1_LostStolen"]["/V"] == "/Yes"
    assert f["P1_Line8_Gender"]["/V"] == "/F" and f["P2_Line1_Status"]["/V"] == "/LPR"
    assert f["P2_Line2a2_NeverReceived"].get("/V") in (None, "/Off")  # derived unchecked stays off


def test_pdf_readback_and_signature_blank(filled) -> None:  # type: ignore[no-untyped-def]
    _p, _inv, _values, out = filled
    f = PdfReader(out).get_fields() or {}
    assert f["P1_Line3a_FamilyName"]["/V"] == "Fictitia"
    assert f["P1_Line9_DateOfBirth"]["/V"] == "01/01/1990"
    assert f["Header_ANumber"]["/V"] == "000123456"
    for name in ("P5_Line6a_Signature", "P5_Line6b_SignatureDate", "P6_Line3a_Signature", "P7_Line2a_Signature"):
        assert f[name].get("/V") in (None, ""), name
    acro = PdfReader(out).trailer["/Root"]["/AcroForm"]
    assert "/XFA" not in acro and acro["/NeedAppearances"].value is False


def test_three_level_verification_passes(root: Path, filled) -> None:  # type: ignore[no-untyped-def]
    p, inv, values, out = filled
    r = verify(root / FORM, out, values, p.body.records, inv, available_renderers())
    assert r["ok"], r
    assert set(r["level3_visual"]) == {"pdfium", "poppler"}
    assert r["level2_appearance"]["widgets_checked"] >= len(values)


def _swap_appearance(src: Path, dst: Path, field: str, blank: Path) -> None:
    """Replace one widget's appearance; with blank=None the /AP is deleted outright."""
    w = PdfWriter(clone_from=PdfReader(src))
    blank_ap = None
    for annot in PdfReader(blank).pages[0]["/Annots"]:
        if annot.get_object().get("/T") == field:
            blank_ap = annot.get_object()["/AP"]["/N"].get_object().get_data()
    for annot in w.pages[0]["/Annots"]:
        a = annot.get_object()
        if a.get("/T") == field:
            a["/AP"]["/N"].get_object().set_data(blank_ap)
    w.write(dst)


def test_stale_appearance_is_caught_by_levels_2_and_3(root: Path, filled, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """/V is right but the appearance still shows the blank field: the value is invisible."""
    p, inv, values, out = filled
    bad = tmp_path / "stale_ap.pdf"
    _swap_appearance(out, bad, "P1_Line3a_FamilyName", root / FORM)
    r = verify(root / FORM, bad, values, p.body.records, inv, available_renderers())
    assert not r["ok"]
    assert r["level1_dictionary"]["ok"]  # the dictionary is still "right" ...
    assert any("P1_Line3a_FamilyName" in f for f in r["level2_appearance"]["failures"])  # ... no appearance carries it
    for renderer in ("pdfium", "poppler"):  # ... and neither renderer shows it
        assert any("P1_Line3a_FamilyName" in f for f in r["level3_visual"][renderer]["failures"]), renderer


def test_missing_appearance_is_caught_by_level_2(root: Path, filled, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """With /AP deleted, PDFium synthesizes an appearance from /V, so a visual check alone can be fooled.
    Level 2 exists for exactly this case (docs/PDF_COMPATIBILITY.md)."""
    p, inv, values, out = filled
    w = PdfWriter(clone_from=PdfReader(out))
    for annot in w.pages[0]["/Annots"]:
        a = annot.get_object()
        if a.get("/T") == "P1_Line3a_FamilyName":
            del a["/AP"]
    bad = tmp_path / "no_ap.pdf"
    w.write(bad)
    r = verify(root / FORM, bad, values, p.body.records, inv, available_renderers())
    assert not r["ok"]
    assert any("no appearance stream" in f for f in r["level2_appearance"]["failures"])


def test_full_page_diff_catches_damage_outside_fields(root: Path, filled, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    p, inv, values, out = filled
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    c.setFillGray(0.2)
    c.rect(40, 300, 150, 40, stroke=0, fill=1)  # an overlay in the label column, outside every field rect
    c.save()
    overlay = PdfReader(io.BytesIO(buf.getvalue())).pages[0]
    w = PdfWriter(clone_from=PdfReader(out))
    w.pages[0].merge_page(overlay)
    bad = tmp_path / "overlay.pdf"
    w.write(bad)
    r = verify(root / FORM, bad, values, p.body.records, inv, available_renderers())
    assert not r["ok"]
    for renderer in ("pdfium", "poppler"):
        page1 = r["level3_visual"][renderer]["pages"][0]
        assert page1["changed_px_outside_fields"] > 1000
        assert any("outside field areas" in f for f in r["level3_visual"][renderer]["failures"])
