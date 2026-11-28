"""CLI path handling across shells.

Windows PowerShell and cmd pass wildcards to programs literally, so FormPilot expands them itself; every
failure is a one-line message, and each step prints the exact next command."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
from conftest import evidence, workbook

from formpilot.cli import main

AS_OF = ["--as-of", "2026-11-27"]


def _review(examples: Path, out: Path, name: str = "exemplar", ev: str | None = "exemplar") -> None:
    args = ["review", str(workbook(examples, name)), "--out", str(out), *AS_OF]
    if ev:
        args += ["--evidence", str(evidence(examples, ev))]
    assert main(args) == 0


def _next_line(text: str) -> list[str]:
    [line] = [ln for ln in text.splitlines() if ln.startswith("next: ")]
    return shlex.split(line.removeprefix("next: "))


def test_literal_wildcard_is_expanded_like_powershell_needs(examples: Path, out: Path,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    _review(examples, out)
    capsys.readouterr()
    pattern = str(out / "review-PKG-*" / "review.json")  # passed unexpanded, exactly as PowerShell does
    assert main(["approve", pattern, "--by", "Demo Reviewer"]) == 0
    assert "approval written" in capsys.readouterr().out
    assert len(list((out / "approvals").glob("APR-*.json"))) == 1


def test_wildcard_with_no_match_or_several_matches(examples: Path, out: Path,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["approve", str(out / "review-PKG-*" / "review.json"), "--by", "x"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("INPUT_NOT_FOUND") and "Traceback" not in err
    _review(examples, out)
    _review(examples, out, "name_change", "name_change")
    capsys.readouterr()
    assert main(["approve", str(out / "review-PKG-*" / "review.json"), "--by", "x"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("AMBIGUOUS_PATH") and "2 files match" in err


def test_missing_and_unreadable_paths_are_one_line_errors(out: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["approve", str(out / "nope" / "review.json"), "--by", "x"]) == 2
    assert capsys.readouterr().err.startswith("INPUT_NOT_FOUND: review.json not found")
    assert main(["approve", str(out), "--by", "x"]) == 2  # a directory where a file is expected
    err = capsys.readouterr().err
    assert err.startswith("INPUT_ERROR") and "Traceback" not in err


def test_printed_next_commands_run_as_printed(examples: Path, out: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _review(examples, out)
    cmd = _next_line(capsys.readouterr().out)
    assert cmd[:2] == ["formpilot", "approve"] and cmd[-2:] == ["--by", "<your name>"]
    cmd[-1] = "Demo Reviewer"
    assert main(cmd[1:]) == 0
    fill_cmd = _next_line(capsys.readouterr().out)
    assert fill_cmd[:2] == ["formpilot", "fill"] and Path(fill_cmd[2]).name.startswith("APR-")
    assert main([*fill_cmd[1:], "--out", str(out)]) == 0
    assert "verified output bundle" in capsys.readouterr().out


def test_review_required_hint_includes_ack_warnings(examples: Path, out: Path,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    _review(examples, out, "name_change", "name_change")
    text = capsys.readouterr().out
    assert "--ack-warnings" in _next_line(text) and "review the warnings" in text


def test_blocked_review_prints_no_approve_command(examples: Path, out: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    _review(examples, out, "with_errors", None)
    text = capsys.readouterr().out
    assert "approval is not possible" in text and "next:" not in text


def test_next_line_uses_windows_quoting_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    from formpilot import cli

    monkeypatch.setattr(cli.os, "name", "nt")
    line = cli._shell_line(["formpilot", "approve", r"out\review-PKG-c4a72faa8ea7\review.json", "--by", "<your name>"])
    assert line == r'formpilot approve out\review-PKG-c4a72faa8ea7\review.json --by "<your name>"'


def test_ambiguity_lists_newest_first_and_suggests_a_runnable_command(examples: Path, out: Path,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    import os
    import time

    _review(examples, out, "name_change", "name_change")
    [older] = out.glob("review-PKG-*")
    old = time.time() - 3600
    os.utime(older / "review.json", (old, old))
    _review(examples, out)
    [newer] = [d for d in out.glob("review-PKG-*") if d != older]
    capsys.readouterr()

    pattern = str(out / "review-PKG-*" / "review.json")
    assert main(["approve", pattern, "--by", "Swayam"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("AMBIGUOUS_PATH") and "will not guess" in err
    assert not (out / "approvals").exists()  # nothing was approved
    listing = err.split("matches, newest first:")[1]
    assert listing.index(newer.name) < listing.index(older.name)
    assert "READY_FOR_REVIEW" in listing and "REVIEW_REQUIRED" in listing
    [line] = [ln for ln in err.splitlines() if "to use the most recent:" in ln]
    cmd = shlex.split(line.split("to use the most recent:", 1)[1])
    assert cmd[0] == "formpilot" and cmd[-2:] == ["--by", "Swayam"]
    assert main(cmd[1:]) == 0  # run verbatim
    import json

    [approval] = (out / "approvals").glob("APR-*.json")
    assert json.loads(approval.read_text(encoding="utf-8"))["package_id"] == newer.name.removeprefix("review-")
