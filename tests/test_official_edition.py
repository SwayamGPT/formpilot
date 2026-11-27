"""The official USCIS Form I-90 (edition 01/20/25): coverage, fill, verification and the eligibility rules
checked against the edition's Instructions."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import make_examples
import pytest
from conftest import AS_OF, evidence, workbook
from pypdf import PdfReader

from formpilot.models import Category, GateState, ProvenanceState, ReviewPackage, Severity
from formpilot.pdf_utils import inspect_pdf
from formpilot.pipeline import approve, fill, review
from formpilot.publish import verify_bundle
from formpilot.review_package import build_package

EDITION = "official-2025-01-20"
F = "form1[0]."


@pytest.fixture(autouse=True)
def _official(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORMPILOT_EDITION", EDITION)


def pkg(root: Path, intake: Path, ev: Path | None = None, as_of: dt.date = AS_OF) -> ReviewPackage:
    return build_package(root, intake, ev, as_of=as_of)


def recs(p: ReviewPackage) -> dict[str, object]:
    return {r.id: r for r in p.body.records}


def checked(p: ReviewPackage) -> set[str]:
    return {r.id for r in p.body.records if r.kind == "checkbox" and r.value is True and r.writes_value}


def case(examples: Path, **kw: object) -> Path:
    return make_examples.write_workbook(examples / "case.xlsx", kw)


def test_inventory_of_the_official_form(root: Path) -> None:
    inv = inspect_pdf(root / "forms/i-90.pdf")
    assert inv.classification == "hybrid" and inv.page_count == 7 and len(inv.fields) == 195
    a_num = inv.fields[F + "#subform[0].#area[1].P1_Line1_AlienNumber[0]"]
    assert a_num.max_len == 9
    state = inv.fields[F + "#subform[0].P1_Line6e_State[0]"]
    assert state.field_type == "/Ch" and "IL" in state.options
    # "select one" items are separate checkboxes, each with its own export value
    assert inv.fields[F + "#subform[1].P2_checkbox1[0]"].export_values == ["/1a"]
    assert inv.fields[F + "#subform[1].P2_checkbox2[5]"].read_only  # Section A, unlocked by XFA
    assert PdfReader(root / "forms/i-90.pdf").is_encrypted


def test_every_official_field_is_classified(root: Path, examples: Path) -> None:
    p = pkg(root, workbook(examples), evidence(examples, "exemplar"))
    c = p.body.coverage
    assert c.status == "COMPLETE" and c.total_discovered == 195 and c.counts["unmapped"] == 0
    assert not c.mapped_but_missing_in_pdf and not c.type_mismatches
    assert p.body.form.official is True and p.body.form.edition_id == EDITION


def test_exemplar_is_ready_and_values_are_form_shaped(root: Path, examples: Path) -> None:
    p = pkg(root, workbook(examples), evidence(examples, "exemplar"))
    assert p.body.gate.state is GateState.READY_FOR_REVIEW, p.body.gate.reasons
    r = recs(p)
    assert r["p1_a_number"].value == "000123456"  # type: ignore[attr-defined]
    assert r["p1_mail_state"].value == "IL" and r["p1_mail_zip"].value == "62701"  # type: ignore[attr-defined]
    assert [r[f"p3_weight_{d}"].value for d in (1, 2, 3)] == ["1", "4", "0"]  # type: ignore[attr-defined]
    assert r["p3_height_in"].value == "6"  # option list is 0-11, not 06  # type: ignore[attr-defined]
    assert {"p1_name_changed_no", "p1_sex_female", "p2_status_lpr", "p2_a_2a", "p3_eye_bro",
            "p3_hair_bro", "p3_race_white", "p5_reads_english"} <= checked(p)
    assert r["p8_hdr_family_name"].value == "Fictitia"  # type: ignore[attr-defined]
    human = {x.id for x in p.body.records if x.state is ProvenanceState.HUMAN_REQUIRED}
    assert human == {"p5_signature", "p5_signature_date"}


def test_official_end_to_end_fill_and_verification(root: Path, examples: Path, out: Path) -> None:
    path, _ = review(workbook(examples), evidence(examples, "exemplar"), out, as_of=AS_OF)
    bundle, audit = fill(approve(path / "review.json", "Demo Reviewer"), out)
    assert verify_bundle(bundle) == []
    v = audit["verification"]
    assert v["ok"] and set(v["level3_visual"]) == {"pdfium", "poppler"}
    for renderer in v["level3_visual"].values():
        assert all(pg["changed_px_outside_fields"] == 0 for pg in renderer["pages"])
    # Acrobat-style incremental save: original bytes, Adobe usage-rights signature, permissions, PDF version and
    # XFA all untouched. (A full rewrite broke the signature and Acrobat showed the values in grey.)
    fill_info = v["fill"]
    assert fill_info["mode"] == "incremental" and fill_info["usage_rights_signed"]
    assert fill_info["original_revision_preserved"] and not fill_info["xfa_stripped"]
    assert "integrity_failures" not in v
    original = (root / "forms/i-90.pdf").read_bytes()
    assert (bundle / "I-90-filled.pdf").read_bytes().startswith(original)
    out_pdf = PdfReader(bundle / "I-90-filled.pdf")
    assert out_pdf.pdf_header == "%PDF-1.7" and out_pdf.is_encrypted
    sig = out_pdf.trailer["/Root"]["/Perms"]["/UR3"].get_object()
    br = [int(x) for x in sig["/ByteRange"]]
    assert br[0] == 0 and br[2] + br[3] == len(original)  # signature still covers exactly the original revision
    original_p = int(PdfReader(root / "forms/i-90.pdf").trailer["/Encrypt"].get_object()["/P"])
    assert int(out_pdf.trailer["/Encrypt"].get_object()["/P"]) == original_p
    fields = out_pdf.get_fields() or {}
    assert fields[F + "#subform[1].P2_checkbox2[5]"]["/V"] == "/2a"  # read-only Section A box, approved fill
    assert fields[F + "#subform[0].P1_Line6e_State[0]"]["/V"] == "IL"
    assert fields[F + "#subform[3].P5_Line6a_SignatureofApplicant[0]"].get("/V") in (None, "")


# ---- eligibility rules checked against the 01/20/25 Instructions


def test_conditional_card_expiring_within_90_days_is_blocked_for_any_reason(root: Path, examples: Path) -> None:
    soon = case(examples, residence_status="CONDITIONAL", application_reason="lost_stolen_destroyed",
                class_of_admission="CR1", date_of_admission=dt.date(2025, 2, 10),
                card_expiration_date=AS_OF + dt.timedelta(days=60))
    p = pkg(root, soon)
    [r] = [x for x in p.body.validation if x.rule == "conditional_card_within_90_days"]
    assert r.status is Severity.ERROR and r.citation and "p.1" in r.citation and "01/20/25" in r.citation
    assert p.body.gate.state is GateState.BLOCKED and not p.body.gate.forceable

    later = case(examples, residence_status="CONDITIONAL", application_reason="lost_stolen_destroyed",
                 class_of_admission="CR1", date_of_admission=dt.date(2025, 2, 10),
                 card_expiration_date=AS_OF + dt.timedelta(days=200))
    q = pkg(root, later)
    assert q.body.gate.state is GateState.READY_FOR_REVIEW, q.body.gate.reasons
    assert "p2_b_3a" in checked(q) and "p2_a_2a" not in checked(q)


@pytest.mark.parametrize(("expires_after_16", "box"), [(True, "p2_a_2g1"), (False, "p2_a_2g2")])
def test_turned_14_box_is_derived_from_card_expiry(root: Path, examples: Path, expires_after_16: bool,
                                                    box: str) -> None:
    dob = AS_OF.replace(year=AS_OF.year - 14) - dt.timedelta(days=10)  # 14th birthday 10 days ago
    sixteenth = dob.replace(year=dob.year + 16)
    expiry = sixteenth + dt.timedelta(days=30 if expires_after_16 else -30)
    p = pkg(root, case(examples, application_reason="turned_14", date_of_birth=dob, card_expiration_date=expiry))
    assert box in checked(p) and ({"p2_a_2g1", "p2_a_2g2"} - {box}).isdisjoint(checked(p))
    deriv = recs(p)[box].derivation  # type: ignore[attr-defined]
    assert "Client!B12" in deriv and "Card!B4" in deriv  # both inputs cited
    assert not [r for r in p.body.validation if r.rule == "turned_14_age"]


def test_turned_14_outside_30_days_is_flagged(root: Path, examples: Path) -> None:
    dob = AS_OF.replace(year=AS_OF.year - 14) - dt.timedelta(days=45)
    p = pkg(root, case(examples, application_reason="turned_14", date_of_birth=dob,
                       card_expiration_date=dob.replace(year=dob.year + 20)))
    [r] = [x for x in p.body.validation if x.rule == "turned_14_age"]
    assert r.status is Severity.ERROR and "2.f" in r.message and "2.j" in r.message


def test_expiring_reason_requires_six_month_window(root: Path, examples: Path) -> None:
    p = pkg(root, case(examples, application_reason="expired_or_expiring",
                       card_expiration_date=AS_OF + dt.timedelta(days=400)))
    [r] = [x for x in p.body.validation if x.rule == "expiring_card_window"]
    assert r.status is Severity.ERROR and "p.5" in (r.citation or "")
    ok = pkg(root, case(examples, application_reason="expired_or_expiring",
                        card_expiration_date=AS_OF + dt.timedelta(days=90)))
    assert ok.body.gate.state is GateState.READY_FOR_REVIEW and "p2_a_2f" in checked(ok)


def test_never_received_and_dhs_error_need_review(root: Path, examples: Path) -> None:
    for reason, rule in (("never_received", "never_received_check"), ("dhs_error", "dhs_error_review")):
        p = pkg(root, case(examples, application_reason=reason))
        [r] = [x for x in p.body.validation if x.rule == rule]
        assert r.status is Severity.WARNING and r.citation and "01/20/25" in r.citation
        assert p.body.gate.state is GateState.REVIEW_REQUIRED


def test_every_eligibility_citation_names_the_verified_edition(root: Path, examples: Path) -> None:
    cases = [case(examples, residence_status="CONDITIONAL", application_reason="expired_or_expiring",
                  card_expiration_date=AS_OF + dt.timedelta(days=30)),
             case(examples, application_reason="name_changed", name_changed="Yes", prior_family_name="Old",
                  prior_given_name="Maria"),
             case(examples, filed_i407_or_abandoned="Yes", ever_in_removal_proceedings="Yes")]
    seen = 0
    for c in cases:
        for r in pkg(root, c).body.validation:
            if r.category is Category.ELIGIBILITY and r.status is not Severity.PASSED:
                seen += 1
                assert r.citation and "Form I-90 Instructions (ed. 01/20/25)" in r.citation and "p." in r.citation
    assert seen >= 5


# ---- official-form field constraints


def test_values_must_fit_the_form(root: Path, examples: Path) -> None:
    p = pkg(root, case(examples, mailing_street="12345 Exceptionally Long Boulevard"))
    [r] = [x for x in p.body.validation if x.rule == "fits_form_field"]
    assert "holds 25" in r.message and r.source_ref == "Addresses!B3"
    assert p.body.gate.state is GateState.BLOCKED


def test_choice_value_must_be_a_form_option(root: Path, examples: Path) -> None:
    p = pkg(root, case(examples, height_inches=13))
    rec = recs(p)["p3_height_in"]
    assert rec.state is ProvenanceState.MISSING and "not one of the options" in (rec.reason or "")  # type: ignore[attr-defined]
    assert p.body.gate.state is GateState.BLOCKED


def test_weight_outside_range_is_000_with_warning(root: Path, examples: Path) -> None:
    p = pkg(root, case(examples, weight_lbs=750))
    assert [recs(p)[f"p3_weight_{d}"].value for d in (1, 2, 3)] == ["0", "0", "0"]  # type: ignore[attr-defined]
    [w] = [x for x in p.body.validation if x.rule == "weight" and x.status is not Severity.PASSED]
    assert w.status is Severity.WARNING and "000" in w.message


def test_class_of_admission_is_three_characters(root: Path, examples: Path) -> None:
    p = pkg(root, case(examples, class_of_admission="IR"))
    assert [x for x in p.body.validation if x.rule == "class_of_admission" and x.status is Severity.ERROR]


def test_full_rewrite_would_break_the_usage_rights_signature(root: Path, tmp_path: Path) -> None:
    """Regression guard for the grey-ink report: pypdf's default full rewrite changes the PDF version and moves
    every byte, so the Adobe signature no longer covers the file. FormPilot must never use it on this form."""
    from pypdf import PdfWriter

    original = (root / "forms/i-90.pdf").read_bytes()
    rewritten = tmp_path / "rewrite.pdf"
    PdfWriter(clone_from=PdfReader(root / "forms/i-90.pdf")).write(rewritten)
    assert not rewritten.read_bytes().startswith(original)
    assert PdfReader(rewritten).pdf_header != "%PDF-1.7"


def test_incremental_save_keeps_strings_decryptable(root: Path, tmp_path: Path) -> None:
    """pypdf's own incremental mode writes appended objects unencrypted; ours encrypts them with the document key."""
    from formpilot.pdf_utils import fill_pdf

    out_pdf = tmp_path / "filled.pdf"
    name = F + "#subform[0].P1_Line3a_FamilyName[0]"
    info = fill_pdf(root / "forms/i-90.pdf", out_pdf, {name: "Fictitia"}, strip_xfa=True)
    assert info.mode == "incremental" and info.original_revision_preserved
    fields = PdfReader(out_pdf).get_fields() or {}
    assert fields[name]["/V"] == "Fictitia"
    assert set(fields) == set(PdfReader(root / "forms/i-90.pdf").get_fields() or {})  # all 213 names decrypt cleanly
