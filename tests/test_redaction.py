from __future__ import annotations

import logging
from pathlib import Path

import pytest
from conftest import AS_OF, evidence, workbook

from formpilot.cli import main
from formpilot.pipeline import review
from formpilot.redact import RedactingFilter, mask, scrub


def test_mask_keeps_only_last_two() -> None:
    assert mask("A-000-123-456") == "•••••••••••56"
    assert mask(None) == "" and mask("") == ""


def test_scrub_free_text() -> None:
    s = scrub("A-Number A-000-123-456, SSN 900-12-3456, mail maria@example.com, acct 000123456789")
    assert "123-456" not in s and "3456" not in s and "maria@" not in s and "000123456789" not in s


def test_logging_filter_redacts(caplog: pytest.LogCaptureFixture) -> None:
    log = logging.getLogger("formpilot.test")
    handler = logging.Handler()
    seen: list[str] = []
    handler.emit = lambda record: seen.append(record.getMessage())  # type: ignore[method-assign]
    handler.addFilter(RedactingFilter())
    log.addHandler(handler)
    try:
        log.warning("loaded %s for %s", "A000123456", "maria.fictitia@example.com")
    finally:
        log.removeHandler(handler)
    assert seen and "000123456" not in seen[0] and "maria" not in seen[0]


def test_report_masks_sensitive_values_by_default(examples: Path, out: Path) -> None:
    path, _ = review(workbook(examples), evidence(examples, "exemplar"), out, as_of=AS_OF)
    html = (path / "report.html").read_text()
    for secret in ("000123456", "A-000-123-456", "123 Example Street", "maria.fictitia@example.com", "2175550147",
                   "62701"):
        assert secret not in html, secret
    assert "Fictitia" in html  # non-sensitive values are shown
    assert "Unredacted report" not in html


def test_unredacted_report_requires_explicit_ack(examples: Path, out: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["review", str(workbook(examples)), "--out", str(out), "--show-pii", "--as-of", "2026-11-27"])
    assert rc == 2 and "PII_ACK_REQUIRED" in capsys.readouterr().err
    assert not any(out.iterdir())
    rc = main(["review", str(workbook(examples)), "--out", str(out), "--show-pii", "--i-acknowledge-pii-exposure",
               "--as-of", "2026-11-27"])
    assert rc == 0
    [bundle] = [d for d in out.iterdir() if d.name.endswith("-pii")]
    html = (bundle / "report.html").read_text()
    assert "Unredacted report" in html and "maria.fictitia@example.com" in html
