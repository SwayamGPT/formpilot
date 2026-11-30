#!/usr/bin/env python3
"""CI guard: nothing generated, and nothing that looks like real PII, may be committed.

Fails when a tracked file
  * lives under out/ (other than out/.gitkeep),
  * is a PDF outside forms/, except the generated fictional documents in examples/ (small, no form fields;
    tests/test_load_intake.py checks they are byte-identical to examples/make_examples.py's output),
  * is larger than 5 MB,
  * contains an SSN-shaped number, a non-example email address, or a non-fictional (non 555-01xx) phone number
    (text files only; the fictional demo data is generated from examples/make_examples.py).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SSN = re.compile(rb"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
EMAIL = re.compile(rb"\b[\w.+-]+@([\w-]+\.)+[A-Za-z]{2,}\b")
PHONE = re.compile(rb"\(?\b\d{3}\)?[ -]\d{3}-\d{4}\b")
ALLOWED_EMAIL = re.compile(rb"@(example\.(com|org|net)|anthropic\.com)\b")
TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".json", ".txt", ".toml", ".html", ".j2", ".cfg", ".lock"}


def _fictional_example(rel: str, p: Path) -> bool:
    """A generated example document: under examples/, small, and not a form (a filled I-90 has /AcroForm)."""
    if not rel.startswith("examples/") or not p.is_file() or p.stat().st_size > 200_000:
        return False
    return b"/AcroForm" not in p.read_bytes()


def main() -> int:
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    problems: list[str] = []
    for rel in files:
        p = ROOT / rel
        if rel.startswith("out/") and rel != "out/.gitkeep":
            problems.append(f"{rel}: generated output must not be committed")
        if rel.lower().endswith(".pdf") and not rel.startswith("forms/") and not _fictional_example(rel, p):
            problems.append(f"{rel}: PDFs may only live in forms/ (or be generated fictional documents in examples/)")
        if p.is_file() and p.stat().st_size > 5_000_000:
            problems.append(f"{rel}: larger than 5 MB")
        if p.suffix in TEXT_SUFFIXES and p.is_file() and rel != "scripts/check_repo_hygiene.py":
            data = p.read_bytes()
            for m in SSN.finditer(data):
                problems.append(f"{rel}: SSN-shaped number {m.group().decode()!r}")
            for m in EMAIL.finditer(data):
                if not ALLOWED_EMAIL.search(m.group()) and not m.group().startswith(b"noreply@"):
                    problems.append(f"{rel}: non-example email address {m.group().decode()!r}")
            for m in PHONE.finditer(data):
                digits = re.sub(rb"\D", b"", m.group())
                if not digits[3:7].startswith(b"5550"):
                    problems.append(f"{rel}: phone number outside the fictional 555-01xx range {m.group().decode()!r}")
    for p in problems:
        print(f"HYGIENE: {p}")
    print("repository hygiene OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
