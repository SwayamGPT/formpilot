"""The four demo scenarios, plus environment drift and verification failure."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from conftest import AS_OF, evidence, workbook
from openpyxl import load_workbook
from pypdf import PdfReader

from formpilot import environment, pipeline
from formpilot.cli import main
from formpilot.errors import FormPilotError
from formpilot.models import GateState
from formpilot.pipeline import approve, fill, review
from formpilot.publish import verify_bundle

ALLOWED_SOURCELESS = {"missing", "not_applicable", "constant", "human_required", "conflict"}


def _approve_clean(examples: Path, out: Path) -> Path:
    path, pkg = review(workbook(examples), evidence(examples, "exemplar"), out, as_of=AS_OF)
    assert pkg.body.gate.state is GateState.READY_FOR_REVIEW
    assert verify_bundle(path) == []
    return approve(path / "review.json", "Demo Reviewer")


def test_scenario_1_clean_flow(examples: Path, out: Path) -> None:
    bundle, audit = fill(_approve_clean(examples, out), out)
    assert bundle.name.startswith("PKG-") and verify_bundle(bundle) == []
    assert {p.name for p in bundle.iterdir()} >= {"I-90-filled.pdf", "audit.json", "report.html", "BUNDLE.json",
                                                  "verification.json", "validation_summary.json", "coverage.json",
                                                  "coverage.txt", "approval.json", "pages"}
    for p in bundle.rglob("*"):
        if p.is_file():
            assert stat.S_IMODE(p.stat().st_mode) == 0o600, p
    v = audit["verification"]
    assert v["ok"] and v["level1_dictionary"]["ok"] and v["level2_appearance"]["ok"]
    assert all(x["ok"] for x in v["level3_visual"].values()) and len(v["level3_visual"]) == 2
    # audit provenance completeness (from the audit file on disk, not memory)
    on_disk = json.loads((bundle / "audit.json").read_text())
    for field in on_disk["fields"]:
        assert field.get("pdf_field")
        assert field.get("source_refs") or field["state"] in ALLOWED_SOURCELESS
        if field["state"] in ALLOWED_SOURCELESS:
            assert field.get("reason"), field["id"]
    sig = PdfReader(bundle / "I-90-filled.pdf").get_fields() or {}
    assert sig["P5_Line6a_Signature"].get("/V") in (None, "")
    assert on_disk["approval"]["package_sha256"] == on_disk["package"]["package_sha256"]


def test_scenario_2_validation_errors_block(examples: Path, out: Path) -> None:
    path, pkg = review(workbook(examples, "with_errors"), None, out, as_of=AS_OF)
    assert pkg.body.gate.state is GateState.BLOCKED
    summary = json.loads((path / "validation_summary.json").read_text())
    cells = {i["cell"] for issues in summary["issues_by_sheet"].values() for i in issues}
    assert {"Client!B2", "Client!B12", "Addresses!B10", "Contact!B2"} <= cells
    # the future DOB also (correctly) makes the 2015 admission date precede birth -> a Card sheet issue
    assert set(summary["issues_by_sheet"]) == {"Client", "Addresses", "Card", "Contact"}
    assert any(i["rule"] == "admission_after_birth" for i in summary["issues_by_sheet"]["Card"])
    with pytest.raises(FormPilotError):
        approve(path / "review.json", "Demo Reviewer")


def test_scenario_3_conflict_not_resolved(examples: Path, out: Path) -> None:
    path, pkg = review(workbook(examples, "conflict"), evidence(examples, "conflict"), out, as_of=AS_OF)
    assert pkg.body.gate.state is GateState.BLOCKED
    html = (path / "report.html").read_text()
    assert "does not choose between them" in html and "conflict" in html


def test_scenario_4_post_approval_tampering(examples: Path, out: Path, capsys: pytest.CaptureFixture[str]) -> None:
    appr = _approve_clean(examples, out)
    wb = load_workbook(workbook(examples))
    wb["Biographics"]["B5"] = 180  # weight
    wb.save(workbook(examples))
    rc = main(["fill", str(appr), "--out", str(out)])
    assert rc == 2
    assert "APPROVAL_INVALIDATED: input_sha256 mismatch" in capsys.readouterr().err
    assert not list(out.glob("PKG-*")) and list(out.glob("failed-*/failure.json"))


def test_renderer_change_warns_but_keeps_approval(examples: Path, out: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    appr = _approve_clean(examples, out)
    real = environment.fingerprint

    def drifted(root: Path) -> dict[str, str]:
        fp = real(root)
        fp["poppler"] = "99.0.0"
        return fp

    monkeypatch.setattr(pipeline, "fingerprint", drifted)
    bundle, audit = fill(appr, out)
    [w] = audit["environment"]["reproducibility_warnings"]
    assert w["code"] == "REPRODUCIBILITY_WARNING" and w["component"] == "poppler" and "re-verification" in w["effect"]
    assert audit["verification"]["ok"] and "environment changed" in audit["verification"]["reverification"]["reason"]
    assert verify_bundle(bundle) == []


def test_verification_failure_publishes_nothing(examples: Path, out: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    appr = _approve_clean(examples, out)
    real_verify = pipeline.verify

    def failing(*a: Any, **k: Any) -> dict[str, Any]:
        r = real_verify(*a, **k)
        r["ok"] = False
        r["level1_dictionary"]["failures"].append("injected failure")
        return r

    monkeypatch.setattr(pipeline, "verify", failing)
    with pytest.raises(FormPilotError) as ei:
        fill(appr, out)
    assert ei.value.code == "VERIFICATION_FAILED"
    assert not list(out.glob("PKG-*")) and not list(out.glob(".staging-*"))
    failure = json.loads(next(out.glob("failed-*/failure.json")).read_text())
    assert "injected failure" in json.dumps(failure)
    assert not list(out.rglob("*.pdf"))


def test_bundles_are_immutable_and_tamper_evident(examples: Path, out: Path) -> None:
    appr = _approve_clean(examples, out)
    bundle, _ = fill(appr, out)
    with pytest.raises(FormPilotError) as ei:
        fill(appr, out)
    assert ei.value.code == "BUNDLE_EXISTS"
    (bundle / "audit.json").chmod(0o600)
    with (bundle / "audit.json").open("a") as fh:
        fh.write(" ")
    assert verify_bundle(bundle) == ["modified file audit.json"]


def test_review_is_deterministic(examples: Path, out: Path) -> None:
    a, p1 = review(workbook(examples), evidence(examples, "exemplar"), out, as_of=AS_OF)
    b, p2 = review(workbook(examples), evidence(examples, "exemplar"), out, as_of=AS_OF)
    assert a == b and p1.package_sha256 == p2.package_sha256


def test_cli_validate_exit_codes(examples: Path) -> None:
    assert main(["validate", str(workbook(examples)), "--evidence", str(evidence(examples, "exemplar")),
                 "--as-of", "2026-11-27"]) == 0
    assert main(["validate", str(workbook(examples, "name_change")), "--evidence",
                 str(evidence(examples, "name_change")), "--as-of", "2026-11-27"]) == 1
    assert main(["validate", str(workbook(examples, "conditional")), "--as-of", "2026-11-27"]) == 2


def test_retention_clean_removes_old_bundles(examples: Path, out: Path) -> None:
    import os
    import time

    path, _ = review(workbook(examples), evidence(examples, "exemplar"), out, as_of=AS_OF)
    assert main(["clean", "--older-than", "1", "--out", str(out)]) == 0 and path.exists()  # too new to delete
    old = time.time() - 3 * 86400
    os.utime(path, (old, old))
    assert main(["clean", "--older-than", "1", "--out", str(out)]) == 0 and not path.exists()


def test_skill_wrapper_runs(root: Path, examples: Path) -> None:
    import subprocess
    import sys

    proc = subprocess.run([sys.executable, str(root / ".claude/skills/uscis-i90-fill/scripts/run.py"), "validate",
                           str(workbook(examples)), "--evidence", str(evidence(examples, "exemplar")),
                           "--as-of", "2026-11-27"], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "READY_FOR_REVIEW" in proc.stdout


def test_missing_second_renderer_stops_before_filling(examples: Path, out: Path, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    """Windows machines often lack Poppler: say so up front instead of failing verification afterwards."""
    from formpilot import render

    appr = _approve_clean(examples, out)
    monkeypatch.setattr(pipeline, "available_renderers", lambda: {"pdfium": render.render_pdfium})
    assert main(["fill", str(appr), "--out", str(out)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("RENDERER_MISSING") and "pdftoppm" in err and "FORMPILOT_PDFTOPPM" in err
    assert not list(out.glob("PKG-*")) and not list(out.rglob("*.pdf"))
    assert json.loads(next(out.glob("failed-*/failure.json")).read_text(encoding="utf-8"))["code"] == "RENDERER_MISSING"


def test_pdftoppm_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import shutil

    from formpilot import render

    monkeypatch.setenv("FORMPILOT_PDFTOPPM", str(tmp_path / "missing.exe"))
    assert render.pdftoppm_path() is None and "poppler" not in render.available_renderers()
    real = shutil.which("pdftoppm")
    assert real is not None
    monkeypatch.setenv("FORMPILOT_PDFTOPPM", real)
    assert render.pdftoppm_path() == real and "poppler" in render.available_renderers()


def test_cli_prints_which_checks_failed(examples: Path, out: Path, monkeypatch: pytest.MonkeyPatch,
                                        capsys: pytest.CaptureFixture[str]) -> None:
    appr = _approve_clean(examples, out)
    real_verify = pipeline.verify

    def failing(*a: Any, **k: Any) -> dict[str, Any]:
        r = real_verify(*a, **k)
        r["ok"] = False
        r["level3_visual"]["poppler"]["failures"].append("injected: value not visible")
        r["level3_visual"]["poppler"]["ok"] = False
        return r

    monkeypatch.setattr(pipeline, "verify", failing)
    assert main(["fill", str(appr), "--out", str(out)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("VERIFICATION_FAILED") and "failed checks:" in err
    assert "level3_visual/poppler: injected: value not visible" in err
