"""Progress events: emitted in order for review and fill, and never part of what is hashed."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from conftest import AS_OF, evidence, workbook

from formpilot.pipeline import approve, fill, review
from formpilot.progress import FILL_STAGES, REVIEW_STAGES
from formpilot.review_package import build_package


def _recorder() -> tuple[list[tuple[str, str, dict[str, Any]]], Any]:
    events: list[tuple[str, str, dict[str, Any]]] = []
    return events, lambda stage, status, info: events.append((stage, status, info))


def test_review_and_fill_emit_every_stage_in_order(examples: Path, out: Path) -> None:
    events, rec = _recorder()
    path, pkg = review(workbook(examples), evidence(examples, "exemplar"), out, as_of=AS_OF, progress=rec)
    done = [s for s, status, _ in events if status == "done"]
    assert done == list(REVIEW_STAGES)
    assert [s for s, status, _ in events if status == "running"] == list(REVIEW_STAGES)
    info = {s: i for s, st, i in events if st == "done"}
    assert info["gate"]["state"] == "READY_FOR_REVIEW" and info["package_hash"]["package_id"] == pkg.package_id

    events.clear()
    fill(approve(path / "review.json", "Demo Reviewer"), out, progress=rec)
    done = [s for s, status, _ in events if status == "done"]
    assert done == list(FILL_STAGES)
    assert all(status != "failed" for _, status, _ in events)


def test_progress_does_not_change_the_package_hash(root: Path, examples: Path) -> None:
    events, rec = _recorder()
    a = build_package(root, workbook(examples), evidence(examples, "exemplar"), as_of=AS_OF)
    b = build_package(root, workbook(examples), evidence(examples, "exemplar"), as_of=AS_OF, progress=rec)
    assert a.package_sha256 == b.package_sha256 and events


def test_failures_are_reported_on_the_failing_stage(examples: Path, out: Path) -> None:
    import pytest

    from formpilot.errors import FormPilotError

    bad = examples / "bad.xlsm"
    bad.write_bytes(workbook(examples).read_bytes())
    events, rec = _recorder()
    with pytest.raises(FormPilotError):
        review(bad, None, out, as_of=AS_OF, progress=rec)
    assert events[-1][0] == "load_intake" and events[-1][1] == "failed"
    assert events[-1][2]["code"] == "INPUT_REJECTED"
