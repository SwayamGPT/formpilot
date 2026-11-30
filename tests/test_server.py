"""The local web UI's backend: automation (inbox, queue, live events), human gates and safety."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import ROOT
from fastapi.testclient import TestClient

from formpilot.server.app import create_app

TERMINAL = {"READY_FOR_REVIEW", "REVIEW_REQUIRED", "BLOCKED", "APPROVED", "VERIFIED", "FAILED", "INPUT_ERROR"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("FORMPILOT_EDITION", "official-2025-01-20")  # the UI demonstrates the official form
    app = create_app(tmp_path / "ws", ROOT, watch_interval=0.2)
    with TestClient(app) as c:
        yield c


def wait(c: TestClient, pred: Any, timeout: float = 120) -> dict[str, Any]:
    start = time.time()
    while time.time() - start < timeout:
        cases = {x["id"]: x for x in c.get("/api/cases").json()["cases"]}
        if pred(cases):
            return cases
        time.sleep(0.2)
    raise AssertionError(f"timed out; last state: { {k: v['state'] for k, v in cases.items()} }")


def settled(ids: list[str]) -> Any:
    return lambda cases: all(i in cases and cases[i]["state"] in TERMINAL for i in ids)


def test_health_reports_form_renderers_and_stages(client: TestClient) -> None:
    h = client.get("/api/health").json()
    assert h["form"]["official"] is True and h["form"]["edition"] == "official-2025-01-20"
    assert set(h["renderers"]) == {"pdfium", "poppler"} and h["can_generate"]
    assert h["stages"]["review"][0] == "load_intake" and h["stages"]["fill"][-1] == "publish_bundle"
    assert set(h["scenarios"]) == {"clean", "errors", "conflict", "name_change", "conditional"}
    every = [s for step in h["steps"].values() for s in step]
    assert list(h["steps"]) == ["read", "check", "approve", "generate"]
    assert sorted(every) == sorted(h["stages"]["review"] + h["stages"]["fill"])  # each stage in exactly one step


def test_other_scenarios_still_load_one_by_one(client: TestClient) -> None:
    ids = client.post("/api/scenarios/conditional").json()["cases"]
    assert wait(client, settled(ids))[ids[0]]["state"] == "BLOCKED"


def test_run_all_scenarios_reach_their_gates_automatically(client: TestClient) -> None:
    ids = client.post("/api/scenarios/all").json()["cases"]
    cases = wait(client, settled(ids))
    states = {cases[i]["scenario"]: cases[i]["state"] for i in ids}
    assert states == {"clean": "READY_FOR_REVIEW", "errors": "BLOCKED", "conflict": "BLOCKED"}  # the demo set
    clean = cases["clean"]
    assert [s for s, v in clean["stages"].items() if v["status"] == "done"][:3] == ["load_intake", "load_evidence",
                                                                                   "normalize"]
    assert clean["stages"]["gate"]["state"] == "READY_FOR_REVIEW"
    assert client.get(f"/files/{clean['review_dir']}/report.html").status_code == 200


def test_dropping_a_workbook_into_the_inbox_starts_a_review(client: TestClient) -> None:
    inbox = Path(client.get("/api/health").json()["inbox"])
    (inbox / "walk-in-client.xlsx").write_bytes((ROOT / "examples" / "intake_exemplar.xlsx").read_bytes())
    cases = wait(client, settled(["walk-in-client"]))
    assert cases["walk-in-client"]["state"] == "READY_FOR_REVIEW"  # no evidence, still clean


def test_events_stream_carries_stage_progress(client: TestClient) -> None:
    app = client.app
    bus = app.state.bus  # type: ignore[attr-defined]
    q = bus.subscribe()
    client.post("/api/scenarios/clean")
    wait(client, settled(["clean"]))
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    stages = [(e["stage"], e["status"]) for e in events if e["type"] == "stage"]
    assert ("load_intake", "running") in stages and ("publish_review", "done") in stages
    assert stages.index(("load_intake", "done")) < stages.index(("gate", "done"))


def test_approve_generate_verify_then_tamper(client: TestClient) -> None:
    client.post("/api/scenarios/clean")
    wait(client, settled(["clean"]))
    r = client.post("/api/cases/clean/approve", json={"by": "Demo Reviewer", "reviewed": False})
    assert r.status_code == 409 and r.json()["code"] == "APPROVAL_REFUSED"  # must confirm the review
    r = client.post("/api/cases/clean/approve", json={"by": "Demo Reviewer", "reviewed": True})
    assert r.json()["case"]["state"] == "APPROVED" and r.json()["case"]["approval_id"].startswith("APR-")
    client.post("/api/cases/clean/fill")
    cases = wait(client, lambda cs: cs["clean"]["state"] in {"VERIFIED", "FAILED"})
    clean = cases["clean"]
    assert clean["state"] == "VERIFIED", clean["error"]
    assert all(clean["stages"][s]["status"] == "done" for s in ("fill_pdf", "verify_l1", "verify_l2",
                                                                 "verify_l3_pdfium", "verify_l3_poppler"))
    assert client.get("/api/cases/clean/verify").json()["ok"]
    assert client.get(f"/files/{clean['bundle_dir']}/I-90-filled.pdf").content.startswith(b"%PDF-1.7")

    change = client.post("/api/cases/clean/tamper").json()["changed"]
    assert change.startswith("Biographics!B")
    cases = wait(client, lambda cs: cs["clean"]["state"] == "FAILED")
    assert cases["clean"]["error"]["code"] == "APPROVAL_INVALIDATED"
    assert cases["clean"]["stages"]["rehash_inputs"]["status"] == "failed"
    assert cases["clean"]["inputs_changed_after_approval"]


def test_blocked_and_review_required_gates(client: TestClient) -> None:
    ids = client.post("/api/scenarios/conflict").json()["cases"] + client.post("/api/scenarios/name_change").json()["cases"]
    wait(client, settled(ids))
    r = client.post("/api/cases/conflict/approve", json={"by": "x", "reviewed": True})
    assert r.status_code == 409 and "BLOCKED" in r.json()["message"]
    r = client.post("/api/cases/name-change/approve", json={"by": "x", "reviewed": True})
    assert r.status_code == 409 and "--ack-warnings" in r.json()["message"]
    r = client.post("/api/cases/name-change/approve", json={"by": "x", "reviewed": True, "ack_warnings": True})
    assert r.json()["case"]["state"] == "APPROVED"


def test_upload_accepts_xlsx_and_rejects_unsafe_files(client: TestClient) -> None:
    data = workbook_bytes()
    r = client.post("/api/cases", files={"intake": ("client.xlsx", data)}, data={"title": "Uploaded client"})
    assert r.status_code == 200
    wait(client, settled([r.json()["case"]]))
    r = client.post("/api/cases", files={"intake": ("macro.xlsm", data)})
    assert r.status_code == 409 and r.json()["code"] == "INPUT_REJECTED"
    r = client.post("/api/cases", files={"intake": ("big.xlsx", b"PK" + b"\0" * 2_100_000)})
    assert r.json()["code"] == "INPUT_TOO_LARGE"
    r = client.post("/api/cases", files={"intake": ("ok.xlsx", data), "evidence": ("../../evil.sh", b"x")})
    assert r.json()["code"] == "INPUT_REJECTED"


def test_cross_origin_posts_are_refused(client: TestClient) -> None:
    r = client.post("/api/scenarios/clean", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "CROSS_ORIGIN_REFUSED"
    assert client.post("/api/scenarios/clean", headers={"Origin": "http://testserver"}).status_code == 200


def test_files_are_confined_to_the_output_folder(client: TestClient) -> None:
    assert client.get("/files/../state.json").status_code == 404
    assert client.get("/files/%2e%2e/state.json").status_code == 404


def test_generate_is_refused_without_poppler(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from formpilot.render import render_pdfium
    from formpilot.server import app as server_app

    client.post("/api/scenarios/clean")
    wait(client, settled(["clean"]))
    client.post("/api/cases/clean/approve", json={"by": "x", "reviewed": True})
    monkeypatch.setattr(server_app, "available_renderers", lambda: {"pdfium": render_pdfium})
    assert client.get("/api/health").json()["can_generate"] is False
    r = client.post("/api/cases/clean/fill")
    assert r.status_code == 409 and r.json()["code"] == "RENDERER_MISSING"


def test_state_survives_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORMPILOT_EDITION", "official-2025-01-20")
    with TestClient(create_app(tmp_path / "ws", ROOT, watch_interval=0.2)) as c:
        c.post("/api/scenarios/clean")
        wait(c, settled(["clean"]))
        c.post("/api/cases/clean/approve", json={"by": "Demo Reviewer", "reviewed": True})
    with TestClient(create_app(tmp_path / "ws", ROOT, watch_interval=0.2)) as c:
        case = wait(c, lambda cs: "clean" in cs)["clean"]
        assert case["state"] == "APPROVED" and case["approved_by"] == "Demo Reviewer"


def test_serve_refuses_public_host() -> None:
    from formpilot.cli import main

    assert main(["serve", "--host", "0.0.0.0", "--no-browser"]) == 2


def workbook_bytes() -> bytes:
    return (ROOT / "examples" / "intake_exemplar.xlsx").read_bytes()


def test_recent_activity_is_replayed_for_a_fresh_page(client: TestClient) -> None:
    client.post("/api/scenarios/errors")
    wait(client, settled(["errors"]))
    recent = client.get("/api/cases").json()["recent"]
    states = [e["case"]["state"] for e in recent if e["type"] == "case" and e["case"]["id"] == "errors"]
    assert "BLOCKED" in states and all("info" not in e or "error" not in e["info"] or "@" not in e["info"]["error"]
                                       for e in recent)


def test_client_disconnect_noise_is_filtered_but_other_errors_are_not() -> None:
    import logging
    import sys

    from formpilot.server.app import _ClientDisconnectFilter

    def record(exc: BaseException | None) -> logging.LogRecord:
        info = (type(exc), exc, None) if exc else None
        return logging.LogRecord("asyncio", logging.ERROR, __file__, 1, "Exception in callback", None, info)

    f = _ClientDisconnectFilter()
    reset = ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host")
    assert not f.filter(record(reset))
    assert not f.filter(record(ConnectionAbortedError()))
    assert f.filter(record(RuntimeError("real problem")))
    assert f.filter(record(None))
    assert sys.exc_info() == (None, None, None)


def test_upload_with_documents_extracts_cites_and_masks(client: TestClient) -> None:
    docs = ROOT / "examples" / "documents"
    files = [("intake", ("name_change.xlsx", (ROOT / "examples" / "intake_name_change.xlsx").read_bytes())),
             ("evidence", ("card.pdf", (docs / "permanent_resident_card.pdf").read_bytes())),
             ("evidence", ("marriage.pdf", (docs / "marriage_certificate.pdf").read_bytes()))]
    cid = client.post("/api/cases", files=files, data={"title": "With documents"}).json()["case"]
    case = wait(client, settled([cid]))[cid]
    assert case["state"] == "READY_FOR_REVIEW"  # the marriage certificate answers the name-change warning
    assert case["stages"]["load_evidence"]["extracted"] == 10
    x = client.get(f"/files/{case['review_dir']}/extraction.json").json()
    card = x["documents"][0]
    assert card["extraction"] == "pdf_text" and all(r["ref"] == "DOC-001 p.1" for r in card["rows"])
    a_number = next(r for r in card["rows"] if r["key"] == "a_number")
    assert a_number["value"].startswith("•") and a_number["status"] == "matches intake"
    assert client.get(f"/files/{case['review_dir']}/{a_number['snippet']}").headers["content-type"] == "image/png"
    f = client.get(f"/files/{case['review_dir']}/fields.json").json()
    row = next(r for r in f["filled"] if r["label"] == "A-Number")
    assert row["masked"] and "000123456" not in json.dumps(f)  # masked exactly like the report
    assert {"Client!B2", "DOC-001 p.1"} <= set(row["refs"])
    assert f["coverage"]["total"] == 195 and f["missing"] == []


def test_upload_refuses_disguised_documents(client: TestClient) -> None:
    files = [("intake", ("ok.xlsx", workbook_bytes())), ("evidence", ("card.pdf", b"MZ\x90\x00not a pdf"))]
    r = client.post("/api/cases", files=files)
    assert r.status_code == 409 and r.json()["code"] == "INPUT_REJECTED"
    files = [("intake", ("ok.xlsx", workbook_bytes())), ("evidence", ("run.exe", b"%PDF-1.7"))]
    assert client.post("/api/cases", files=files).json()["code"] == "INPUT_REJECTED"
