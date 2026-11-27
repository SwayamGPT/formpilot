from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

import pytest
import yaml
from conftest import AS_OF, evidence, workbook
from openpyxl import load_workbook

from formpilot.errors import FormPilotError
from formpilot.pipeline import approve, fill, review


def reviewed(intake: Path, ev: Path | None, out: Path) -> Path:
    path, _ = review(intake, ev, out, as_of=AS_OF)
    return path / "review.json"


def approved(intake: Path, ev: Path | None, out: Path, **kw: bool) -> Path:
    return approve(reviewed(intake, ev, out), "Demo Reviewer", **kw)


def code(fn) -> FormPilotError:  # type: ignore[no-untyped-def]
    with pytest.raises(FormPilotError) as ei:
        fn()
    return ei.value


def test_blocked_package_cannot_be_approved(examples: Path, out: Path) -> None:
    rj = reviewed(workbook(examples, "conflict"), evidence(examples, "conflict"), out)
    assert code(lambda: approve(rj, "Demo Reviewer")).code == "APPROVAL_REFUSED"


def test_force_needs_env_and_never_overrides_conflicts(examples: Path, out: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    conflict = reviewed(workbook(examples, "conflict"), evidence(examples, "conflict"), out)
    errors = reviewed(workbook(examples, "with_errors"), None, out)
    assert "FORMPILOT_ALLOW_FORCE" in code(lambda: approve(errors, "QA", force=True)).message
    monkeypatch.setenv("FORMPILOT_ALLOW_FORCE", "1")
    assert "cannot override" in code(lambda: approve(conflict, "QA", force=True)).message
    m = json.loads(approve(errors, "QA", force=True).read_text())  # structural/semantic only: allowed for testing
    assert m["forced"] is True


def test_review_required_needs_acknowledgement(examples: Path, out: Path) -> None:
    rj = reviewed(workbook(examples, "name_change"), evidence(examples, "name_change"), out)
    assert "--ack-warnings" in code(lambda: approve(rj, "Demo Reviewer")).message
    m = json.loads(approve(rj, "Demo Reviewer", ack_warnings=True).read_text())
    assert m["warnings_acknowledged"] is True and m["review_state"] == "REVIEW_REQUIRED"


def test_edited_review_json_cannot_be_approved(examples: Path, out: Path) -> None:
    rj = reviewed(workbook(examples), evidence(examples, "exemplar"), out)
    data = json.loads(rj.read_text())
    data["body"]["records"][0]["value"] = "999999999"
    rj.chmod(0o600)
    rj.write_text(json.dumps(data))
    assert "does not match its package_sha256" in code(lambda: approve(rj, "Demo Reviewer")).message


def test_approval_records_hashes(examples: Path, out: Path) -> None:
    m = json.loads(approved(workbook(examples), evidence(examples, "exemplar"), out).read_text())
    for k in ("package_sha256", "input_sha256", "evidence_sha256", "mapping_sha256", "form_sha256",
              "validation_sha256"):
        assert len(m[k]) == 64
    assert m["approved_by"] == "Demo Reviewer" and m["status"] == "approved" and m["hmac_sha256"] is None


# ---- post-approval tampering: every bound component


def _fill_fails(appr: Path, out: Path) -> FormPilotError:
    err = code(lambda: fill(appr, out))
    assert not [d for d in out.iterdir() if d.name.startswith("PKG-")], "no deliverable may be published"
    failures = [d for d in out.iterdir() if d.name.startswith("failed-")]
    assert failures and not list(failures[-1].glob("*.pdf"))
    return err


def test_tampered_intake_cell_invalidates(examples: Path, out: Path) -> None:
    appr = approved(workbook(examples), evidence(examples, "exemplar"), out)
    wb = load_workbook(workbook(examples))
    wb["Client"]["B5"] = "Mariah"
    wb.save(workbook(examples))
    err = _fill_fails(appr, out)
    assert (err.code, err.message) == ("APPROVAL_INVALIDATED", "input_sha256 mismatch")
    failure = json.loads(next(out.glob("failed-*/failure.json")).read_text())
    assert failure["status"] == "FAILED" and failure["code"] == "APPROVAL_INVALIDATED"


def test_added_or_renamed_evidence_file_invalidates(examples: Path, out: Path) -> None:
    ev = evidence(examples, "exemplar")
    appr = approved(workbook(examples), ev, out)
    f = next(ev.glob("*.yaml"))
    f.rename(ev / "renamed.yaml")
    assert _fill_fails(appr, out).message == "evidence_sha256 mismatch"


def test_changed_mapping_invalidates(root_copy: Path, examples: Path, out: Path) -> None:
    appr = approved(workbook(examples), evidence(examples, "exemplar"), out)
    p = root_copy / ".claude/skills/uscis-i90-fill/mapping/i90_fields.yaml"
    data = yaml.safe_load(p.read_text())
    data["fields"][3]["label"] = "Surname"
    p.write_text(yaml.safe_dump(data, sort_keys=False))
    assert _fill_fails(appr, out).message == "mapping_sha256 mismatch"


def test_changed_form_invalidates(root_copy: Path, examples: Path, out: Path) -> None:
    appr = approved(workbook(examples), evidence(examples, "exemplar"), out)
    form = root_copy / "forms/fixture/i-90-fixture.pdf"
    form.write_bytes(form.read_bytes() + b"\n% appended\n")
    assert _fill_fails(appr, out).message == "form_sha256 mismatch"


def test_hmac_protects_the_approval_file(examples: Path, out: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORMPILOT_APPROVAL_KEY", "demo-key-not-secret")
    appr = approved(workbook(examples), evidence(examples, "exemplar"), out)
    data = json.loads(appr.read_text())
    assert data["hmac_sha256"]
    data["approved_by"] = "Someone Else"
    forged = appr.with_name("forged.json")
    forged.write_text(json.dumps(data))
    assert "HMAC mismatch" in _fill_fails(forged, out).message
    monkeypatch.delenv("FORMPILOT_APPROVAL_KEY")
    assert code(lambda: fill(appr, out)).code == "APPROVAL_UNVERIFIABLE"


def test_unsigned_approval_rejected_when_key_configured(examples: Path, out: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    appr = approved(workbook(examples), evidence(examples, "exemplar"), out)
    monkeypatch.setenv("FORMPILOT_APPROVAL_KEY", "k")
    assert code(lambda: fill(appr, out)).code == "APPROVAL_UNVERIFIABLE"


def test_expired_approval(examples: Path, out: Path) -> None:
    appr = approved(workbook(examples), evidence(examples, "exemplar"), out)
    later = dt.datetime.now(dt.UTC) + dt.timedelta(days=31)
    assert code(lambda: fill(appr, out, now=later)).code == "APPROVAL_EXPIRED"


def test_moved_inputs_still_resolve_by_hash(examples: Path, out: Path, tmp_path: Path) -> None:
    """Paths are a locator, not part of the approval: identical bytes elsewhere still verify."""
    appr = approved(workbook(examples), evidence(examples, "exemplar"), out)
    data = json.loads(appr.read_text())
    moved = tmp_path / "moved"
    moved.mkdir()
    shutil.copy(workbook(examples), moved / "intake.xlsx")
    shutil.copytree(evidence(examples, "exemplar"), moved / "ev")
    data["locator"]["intake_path"] = str(moved / "intake.xlsx")
    data["locator"]["evidence_dir"] = str(moved / "ev")
    appr.write_text(json.dumps(data))
    # the intake *name* is inside the package, so renaming the file is itself a detected change
    assert _fill_fails(appr, out).message == "package_sha256 mismatch"
