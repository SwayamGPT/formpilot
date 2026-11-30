"""Information extraction from text PDFs: values with page + box, honest warnings, safe input handling."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import make_examples
import pytest
from conftest import AS_OF, ROOT, evidence, seeded_evidence, workbook

from formpilot.errors import FormPilotError
from formpilot.loaders.documents import MAX_PDF_PAGES, extract_document, load_templates
from formpilot.review_package import build_package

TEMPLATES = load_templates(ROOT)


def _pdf(path: Path, lines: list[tuple[float, float, str]], pages: int = 1, encrypt: bool = False) -> Path:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, invariant=1,
                      encrypt="secret" if encrypt else None)  # type: ignore[arg-type]
    for _ in range(pages):
        c.setFont("Helvetica", 11)
        for x, y, text in lines:
            c.drawString(x, y, text)
        c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())
    return path


def test_pr_card_values_come_with_page_and_box(tmp_path: Path) -> None:
    r = extract_document(make_examples.write_pr_card(tmp_path / "card.pdf"), TEMPLATES)
    got = {v.key: v for v in r.values}
    assert r.doc_type == "permanent_resident_card" and r.notes == []
    assert got["a_number"].value == "A000123456" and got["a_number"].page == 1
    assert got["date_of_birth"].text == "01 JAN 1990" and got["date_of_birth"].value == "1990-01-01"
    assert got["class_of_admission"].value == "IR1"  # not the "Country of Birth" label beside it
    x0, y0, x1, y1 = got["a_number"].bbox
    assert x0 < x1 and y0 < y1 and got["a_number"].placement == "below_label"


def test_marriage_certificate_reads_label_colon_value(tmp_path: Path) -> None:
    r = extract_document(make_examples.write_marriage_certificate(tmp_path / "m.pdf"), TEMPLATES)
    assert r.doc_type == "name_change_document"
    assert {v.key: v.value for v in r.values} == {"family_name": "FICTITIA-NOVAK", "prior_family_name": "FICTITIA"}


def test_conflicting_card_is_found_by_extraction(root: Path, examples: Path) -> None:
    pkg = build_package(root, workbook(examples, "conflict"), evidence(examples, "conflict"), as_of=AS_OF)
    conflicts = {k for k, fv in pkg.body.profile.values.items() if fv.conflict}
    assert {"a_number", "country_of_birth"} <= conflicts
    a = pkg.body.profile.values["a_number"].conflict
    assert a is not None and any(v.source.reliability == "document_extracted" and v.source.bbox for v in a.values)


def test_name_change_document_upload_resolves_the_warning(root: Path, examples: Path, tmp_path: Path) -> None:
    ev = tmp_path / "ev"
    make_examples.write_pr_card(ev / "card.pdf")
    make_examples.write_marriage_certificate(ev / "marriage.pdf")
    pkg = build_package(root, workbook(examples, "name_change"), ev, as_of=AS_OF)
    assert pkg.body.gate.state == "READY_FOR_REVIEW"
    assert [d.type for d in pkg.body.profile.documents] == ["permanent_resident_card", "name_change_document"]


def test_scanned_or_unknown_documents_become_warnings_not_values(root: Path, examples: Path, tmp_path: Path) -> None:
    ev = tmp_path / "ev"
    ev.mkdir()
    _pdf(ev / "a_scan.pdf", [])  # no text layer at all
    _pdf(ev / "b_letter.pdf", [(72, 700, "Letter from a friend - FICTIONAL")])
    pkg = build_package(root, workbook(examples), ev, as_of=AS_OF)
    msgs = [r.message for r in pkg.body.validation if r.rule == "document_extraction"]
    assert any("no text layer" in m for m in msgs) and any("not recognised" in m for m in msgs)
    assert pkg.body.gate.state == "REVIEW_REQUIRED"  # a person has to look; nothing was invented
    assert all(not fv.corroborated_by for fv in pkg.body.profile.values.values())


def test_ambiguous_or_missing_labels_are_not_guessed(tmp_path: Path) -> None:
    lines = [(72, 720, "PERMANENT RESIDENT CARD"), (72, 700, "FICTIONAL SPECIMEN"),
             (72, 660, "Surname"), (72, 646, "ONE"), (300, 660, "Surname"), (300, 646, "TWO")]
    r = extract_document(_pdf(tmp_path / "c.pdf", lines), TEMPLATES)
    assert "family_name" not in {v.key for v in r.values}
    assert any("appears 2 times" in m for m, _ in r.notes)
    assert any("'USCIS#' not found" in m for m, _ in r.notes)


@pytest.mark.parametrize("case", ["not_pdf", "encrypted", "too_many_pages", "not_fictional"])
def test_unsafe_documents_are_rejected(tmp_path: Path, case: str) -> None:
    p = tmp_path / "doc.pdf"
    if case == "not_pdf":
        p.write_bytes(b"MZ\x90\x00 this is an executable")
    elif case == "encrypted":
        _pdf(p, [(72, 700, "PERMANENT RESIDENT CARD FICTIONAL")], encrypt=True)
    elif case == "too_many_pages":
        _pdf(p, [(72, 700, "FICTIONAL")], pages=MAX_PDF_PAGES + 1)
    else:
        _pdf(p, [(72, 700, "PERMANENT RESIDENT CARD"), (72, 680, "Surname"), (72, 666, "REAL PERSON")])
    with pytest.raises(FormPilotError) as e:
        extract_document(p, TEMPLATES)
    assert e.value.code == "INPUT_REJECTED"


def test_extraction_is_deterministic(root: Path, examples: Path) -> None:
    a = build_package(root, workbook(examples), evidence(examples, "exemplar"), as_of=AS_OF)
    b = build_package(root, workbook(examples), evidence(examples, "exemplar"), as_of=AS_OF)
    assert a.package_sha256 == b.package_sha256


def test_seeded_metadata_naming_a_pdf_wins_over_extracting_it(root: Path, examples: Path, tmp_path: Path) -> None:
    ev = seeded_evidence(tmp_path)  # DOC-001 metadata whose filename is fictional_pr_card.pdf
    make_examples.write_pr_card(ev / "fictional_pr_card.pdf", {"a_number": "A999999999"})
    pkg = build_package(root, workbook(examples), ev, as_of=AS_OF)
    docs: list[Any] = pkg.body.profile.documents
    assert [(d.id, d.extraction) for d in docs] == [("DOC-001", "manually_seeded")]
    assert pkg.body.profile.values["a_number"].conflict is None  # the PDF was not read a second time


def test_tampering_with_a_document_after_approval_invalidates_it(examples: Path, out: Path) -> None:
    from formpilot.pipeline import approve, fill, review

    ev = evidence(examples, "exemplar")
    path, _ = review(workbook(examples), ev, out, as_of=AS_OF)
    appr = approve(path / "review.json", "Demo Reviewer")
    make_examples.write_pr_card(ev / "permanent_resident_card.pdf", {"given_name": "MARIO"})
    with pytest.raises(FormPilotError) as e:
        fill(appr, out)
    assert e.value.code == "APPROVAL_INVALIDATED" and "evidence_sha256" in e.value.message
