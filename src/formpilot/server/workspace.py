"""Workspace: the inbox of cases, their state, and where outputs go.

Layout (default ``./workspace``)::

    inbox/<case>/intake.xlsx        one folder per case (a bare ``inbox/<name>.xlsx`` is moved into one)
    inbox/<case>/evidence/*.yaml    optional seeded evidence metadata
    out/                            review bundles, approvals, verified bundles, failure records
    state.json                      case states, so approvals and results survive a restart
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from formpilot.errors import FormPilotError
from formpilot.integrity import evidence_dir_hashes, sha256_file, sha256_json

MAX_UPLOAD_BYTES = 2_000_000
_SLUG = re.compile(r"[^a-z0-9-]+")

#: One-click demo cases: (title, intake workbook in examples/, evidence folder in examples/evidence/ or None, story)
SCENARIOS: dict[str, tuple[str, str, str | None, str]] = {
    "clean": ("Clean case", "intake_exemplar.xlsx", "exemplar",
              "Intake and seeded PR-card evidence agree: READY for review, approve, generate, verify."),
    "errors": ("Validation errors", "intake_with_errors.xlsx", None,
               "Future date of birth, short A-Number, bad ZIP/phone, missing physical address: BLOCKED."),
    "conflict": ("Evidence conflict", "intake_conflict.xlsx", "conflict",
                 "A-Number and country of birth disagree with the card: BLOCKED, never auto-resolved."),
    "name_change": ("Name change", "intake_name_change.xlsx", "name_change",
                    "Card shows the prior name (matched correctly); missing name-change document: REVIEW."),
    "conditional": ("Conditional resident", "intake_conditional.xlsx", None,
                    "2-year card expiring within 90 days: eligibility flag for attorney review, BLOCKED."),
}

#: What "Load demo cases" loads: one case to approve and generate, and two the gate must block.
DEMO_SET = ("clean", "errors", "conflict")


def slugify(name: str) -> str:
    s = _SLUG.sub("-", name.lower()).strip("-")
    return s[:60] or "case"


@dataclass
class Case:
    id: str
    title: str
    scenario: str | None = None
    state: str = "QUEUED"  # QUEUED, REVIEWING, READY_FOR_REVIEW, REVIEW_REQUIRED, BLOCKED, APPROVED, GENERATING,
    #                        VERIFIED, FAILED, INPUT_ERROR
    input_key: str | None = None
    package_id: str | None = None
    review_dir: str | None = None
    approval: str | None = None
    approval_id: str | None = None
    approved_by: str | None = None
    bundle_dir: str | None = None
    counts: dict[str, int] = field(default_factory=dict)
    error: dict[str, str] | None = None
    inputs_changed_after_approval: bool = False
    stages: dict[str, dict[str, Any]] = field(default_factory=dict)
    run: str | None = None  # "review" or "fill": which pipeline the stages belong to
    updated_at: str = ""

    def touch(self) -> None:
        self.updated_at = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class Workspace:
    def __init__(self, root: Path, repo_root: Path) -> None:
        self.root = root.resolve()
        self.repo_root = repo_root
        self.inbox = self.root / "inbox"
        self.out = self.root / "out"
        self.state_file = self.root / "state.json"
        self.lock = threading.RLock()
        self.cases: dict[str, Case] = {}
        for d in (self.inbox, self.out):
            d.mkdir(parents=True, exist_ok=True)
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        if not self.state_file.is_file():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for raw in data.get("cases", []):
            try:
                case = Case(**raw)
            except TypeError:
                continue
            if case.state in {"QUEUED", "REVIEWING", "GENERATING"}:
                case.state = "QUEUED"  # interrupted by a restart; the inbox scan re-queues it
            self.cases[case.id] = case

    def save(self) -> None:
        with self.lock:
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"cases": [asdict(c) for c in self.cases.values()]}, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.state_file)

    # ------------------------------------------------------------------ inbox
    def case_dir(self, case_id: str) -> Path:
        p = (self.inbox / case_id).resolve()
        if not p.is_relative_to(self.inbox):
            raise FormPilotError("REFUSED", "path outside the workspace inbox")
        return p

    def intake_of(self, case_id: str) -> Path:
        return self.case_dir(case_id) / "intake.xlsx"

    def evidence_of(self, case_id: str) -> Path | None:
        ev = self.case_dir(case_id) / "evidence"
        return ev if ev.is_dir() and any(ev.iterdir()) else None

    def adopt_loose_workbooks(self) -> None:
        """A workbook dropped straight into inbox/ becomes inbox/<name>/intake.xlsx."""
        for f in sorted(self.inbox.glob("*.xlsx")):
            target = self.inbox / self.unique_id(slugify(f.stem))
            target.mkdir()
            shutil.move(str(f), target / "intake.xlsx")

    def input_key(self, case_id: str) -> str | None:
        intake = self.intake_of(case_id)
        if not intake.is_file():
            return None
        ev_sha, _ = evidence_dir_hashes(self.evidence_of(case_id))
        return sha256_json([sha256_file(intake), ev_sha])

    def unique_id(self, base: str) -> str:
        i, cid = 1, base
        while (self.inbox / cid).exists() or cid in self.cases:
            i += 1
            cid = f"{base}-{i}"
        return cid

    # ------------------------------------------------------------------ creating cases
    def add_scenario(self, name: str) -> str:
        if name not in SCENARIOS:
            raise FormPilotError("UNKNOWN_SCENARIO", f"no demo scenario named {name!r}")
        title, workbook, ev, _story = SCENARIOS[name]
        examples = self.repo_root / "examples"
        cid = self.unique_id(slugify(name))
        target = self.inbox / cid
        target.mkdir()
        shutil.copyfile(examples / workbook, target / "intake.xlsx")
        if ev:
            shutil.copytree(examples / "evidence" / ev, target / "evidence")
        with self.lock:
            self.cases[cid] = Case(id=cid, title=title, scenario=name)
            self.cases[cid].touch()
        return cid

    def add_upload(self, title: str, intake_name: str, intake: bytes,
                   evidence: list[tuple[str, bytes]]) -> str:
        if not intake_name.lower().endswith(".xlsx"):
            raise FormPilotError("INPUT_REJECTED", "the intake must be an .xlsx workbook (macro-enabled files are "
                                 "rejected)")
        if len(intake) > MAX_UPLOAD_BYTES or any(len(b) > MAX_UPLOAD_BYTES for _, b in evidence):
            raise FormPilotError("INPUT_TOO_LARGE", f"each file must be under {MAX_UPLOAD_BYTES} bytes")
        for name, data in evidence:
            suffix = Path(name).suffix.lower()
            if suffix not in {".pdf", ".yaml", ".yml"}:
                raise FormPilotError("INPUT_REJECTED", f"supporting document {name!r} must be a PDF (or .yaml "
                                     "metadata)")
            if suffix == ".pdf" and not data[:1024].lstrip().startswith(b"%PDF-"):
                raise FormPilotError("INPUT_REJECTED", f"{name!r} is not a PDF file")
        cid = self.unique_id(slugify(title or Path(intake_name).stem))
        target = self.inbox / cid
        target.mkdir()
        (target / "intake.xlsx").write_bytes(intake)
        if evidence:
            (target / "evidence").mkdir()
            for i, (name, data) in enumerate(evidence, start=1):
                ext = ".pdf" if name.lower().endswith(".pdf") else ".yaml"
                (target / "evidence" / f"{i:02d}-{slugify(Path(name).stem)}{ext}").write_bytes(data)
        with self.lock:
            self.cases[cid] = Case(id=cid, title=title or Path(intake_name).stem)
            self.cases[cid].touch()
        return cid

    def tamper(self, case_id: str) -> str:
        """Demo only: change one intake cell after approval (weight +5 lb), as an attacker or a typo would."""
        from openpyxl import load_workbook

        intake = self.intake_of(case_id)
        wb = load_workbook(intake)
        ws = wb["Biographics"]
        for row in ws.iter_rows(min_row=2):
            if row[3].value == "weight_lbs":
                old = row[1].value
                row[1].value = (old if isinstance(old, int) else 150) + 5
                wb.save(intake)
                return f"{ws.title}!B{row[1].row}: {old} -> {row[1].value}"
        raise FormPilotError("TAMPER_FAILED", "weight row not found")

    # ------------------------------------------------------------------ views
    def snapshot(self, case: Case) -> dict[str, Any]:
        d = asdict(case)
        d["story"] = SCENARIOS[case.scenario][3] if case.scenario in SCENARIOS else None
        d["has_evidence"] = self.evidence_of(case.id) is not None if self.case_dir(case.id).exists() else False
        return d

    def snapshots(self) -> list[dict[str, Any]]:
        with self.lock:
            return [self.snapshot(c) for c in sorted(self.cases.values(), key=lambda c: c.updated_at, reverse=True)]
