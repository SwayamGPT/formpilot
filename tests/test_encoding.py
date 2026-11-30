"""Text I/O must not depend on the platform's default encoding.

On Windows the default is cp1252, while FormPilot writes UTF-8 (masked values contain "•"). Reading
review.json with the default encoding changed its content, so `approve` refused an untouched package
("review.json body does not match its package_sha256")."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT, evidence, workbook

NOT_TEXT_IO = {"os.open", "Image.open", "zipfile.ZipFile", "webbrowser.open"}  # not text file I/O


def _mode(node: ast.Call, index: int) -> str | None:
    args = [a for a in node.args[index:index + 1]] + [k.value for k in node.keywords if k.arg == "mode"]
    for a in args:
        if isinstance(a, ast.Constant) and isinstance(a.value, str):
            return a.value
    return None


def _calls_missing_encoding(path: Path) -> list[str]:
    """Calls that read or write text with the platform default encoding.

    Covered: ``Path.read_text()`` / ``Path.write_text(data)`` (one positional argument; FormPilot's own
    ``Bundle.write_text(rel, text)`` encodes UTF-8 itself), builtin ``open(file, mode)``, ``Path.open(mode)`` and
    ``os.fdopen(fd, mode)`` in text mode."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    problems = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        kwargs = {k.arg for k in node.keywords}
        if isinstance(func, ast.Attribute):
            name = func.attr
            qual = f"{func.value.id}.{name}" if isinstance(func.value, ast.Name) else name
        elif isinstance(func, ast.Name):
            name = qual = func.id
        else:
            continue
        if qual in NOT_TEXT_IO:
            continue
        if name == "read_text":
            bad = not node.args and "encoding" not in kwargs
        elif name == "write_text":
            bad = len(node.args) == 1 and "encoding" not in kwargs
        elif qual in {"open", "os.fdopen"}:  # builtin open(file, mode) / os.fdopen(fd, mode)
            mode = _mode(node, 1) or "r"
            bad = "b" not in mode and "encoding" not in kwargs
        elif name == "open" and isinstance(func, ast.Attribute):  # Path.open(mode)
            mode = _mode(node, 0) or "r"
            bad = "b" not in mode and "encoding" not in kwargs
        else:
            continue
        if bad:
            problems.append(f"{path.relative_to(ROOT)}:{node.lineno}: {qual}() without encoding=")
    return problems


def test_every_text_io_call_names_its_encoding() -> None:
    files = sorted((ROOT / "src").rglob("*.py")) + [ROOT / "examples" / "make_examples.py",
                                                     ROOT / "scripts" / "check_repo_hygiene.py"]
    problems = [p for f in files for p in _calls_missing_encoding(f)]
    assert not problems, "\n".join(problems)


@pytest.mark.skipif(sys.platform == "win32", reason="simulates a non-UTF-8 default on POSIX")
def test_review_approve_fill_with_a_non_utf8_default_encoding(examples: Path, tmp_path: Path) -> None:
    """Run the CLI where Python's default text encoding is ASCII (stricter than Windows' cp1252)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LC_", "LANG", "PYTHONUTF8"))}
    env.update(LC_ALL="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0", PYTHONPATH=str(ROOT / "src"),
               FORMPILOT_ROOT=str(ROOT), FORMPILOT_EDITION="fixture-2026-11")
    out = tmp_path / "out"

    def run(*args: str) -> str:
        proc = subprocess.run([sys.executable, "-m", "formpilot", *args], env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", check=False)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    check = subprocess.run([sys.executable, "-c", "import locale; print(locale.getpreferredencoding(False))"],
                           env=env, capture_output=True, text=True, check=True)
    assert "utf" not in check.stdout.lower(), "the simulation did not take effect"

    run("review", str(workbook(examples)), "--evidence", str(evidence(examples, "exemplar")), "--out", str(out),
        "--as-of", "2026-11-27")
    [review_json] = out.glob("review-PKG-*/review.json")
    assert "•".encode() in review_json.read_bytes()  # the package really contains non-ASCII text
    run("approve", str(review_json), "--by", "Demo Reviewer")
    [approval] = (out / "approvals").glob("APR-*.json")
    assert "verified output bundle" in run("fill", str(approval), "--out", str(out))
    [bundle] = out.glob("PKG-*")
    assert run("verify-bundle", str(bundle)).strip() == "bundle OK"
