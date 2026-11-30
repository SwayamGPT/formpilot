from __future__ import annotations

import datetime as dt
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))

import make_examples  # noqa: E402

AS_OF = dt.date(2026, 11, 27)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("FORMPILOT_APPROVAL_KEY", "FORMPILOT_ALLOW_FORCE", "FORMPILOT_APPROVAL_MAX_AGE_DAYS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FORMPILOT_ROOT", str(ROOT))
    # Most tests pin the synthetic fixture edition (stable, small); tests/test_official_edition.py covers the
    # official USCIS edition explicitly.
    monkeypatch.setenv("FORMPILOT_EDITION", "fixture-2026-11")


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


@pytest.fixture
def examples(tmp_path: Path) -> Path:
    """Fresh copies of all demo inputs, safe to tamper with."""
    out = tmp_path / "examples"
    make_examples.build_all(out)
    return out


@pytest.fixture
def out(tmp_path: Path) -> Path:
    d = tmp_path / "out"
    d.mkdir()
    return d


@pytest.fixture
def root_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private copy of the project config (forms, mapping, schemas, templates) for tamper tests."""
    r = tmp_path / "root"
    for rel in ("forms", "schemas", "templates", ".claude/skills/uscis-i90-fill/mapping"):
        shutil.copytree(ROOT / rel, r / rel)
    shutil.copy(ROOT / "requirements.lock", r / "requirements.lock")
    monkeypatch.setenv("FORMPILOT_ROOT", str(r))
    return r


def workbook(examples: Path, name: str = "exemplar") -> Path:
    return examples / f"intake_{name}.xlsx"


def evidence(examples: Path, name: str) -> Path:
    return examples / "evidence" / name


def seeded_evidence(tmp_path: Path) -> Path:
    """A fresh copy of the hand-written (manually seeded) evidence metadata, the YAML path."""
    d = tmp_path / "seeded"
    shutil.copytree(ROOT / "tests" / "fixtures" / "evidence_seeded", d)
    return d
