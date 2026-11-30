"""Inbox watcher: a case folder (or a bare workbook) appearing in inbox/ is reviewed automatically.

Polling once a second keeps this dependency-free and identical on Windows, macOS and Linux. A case is keyed by
the hash of its intake and evidence, so saving an unchanged file does nothing. A case that has been approved is
never silently re-reviewed: a changed input is flagged instead, and generating the PDF will then refuse with
APPROVAL_INVALIDATED.
"""

from __future__ import annotations

import contextlib
import threading

from formpilot.server.jobs import Jobs
from formpilot.server.workspace import Case, Workspace

LOCKED_STATES = {"APPROVED", "GENERATING", "VERIFIED"}


class InboxWatcher:
    def __init__(self, ws: Workspace, jobs: Jobs, interval: float = 1.0) -> None:
        self.ws = ws
        self.jobs = jobs
        self.interval = interval
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="formpilot-inbox", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def scan(self) -> None:
        ws = self.ws
        ws.adopt_loose_workbooks()
        for d in sorted(p for p in ws.inbox.iterdir() if p.is_dir()):
            key = ws.input_key(d.name)
            if key is None:
                continue  # still being copied, or no intake.xlsx
            with ws.lock:
                case = ws.cases.get(d.name)
                if case is None:
                    case = ws.cases[d.name] = Case(id=d.name, title=d.name.replace("-", " ").title())
                    case.touch()
                if key == case.input_key and case.state not in {"QUEUED"}:
                    continue
                if case.state in LOCKED_STATES or (case.state == "FAILED" and case.approval):
                    if key != case.input_key and not case.inputs_changed_after_approval:
                        case.inputs_changed_after_approval = True
                        self.jobs.publish_case(case)
                    continue
            self.jobs.enqueue("review", d.name)
        with ws.lock:  # forget cases whose folder was deleted
            for cid in [c for c in ws.cases if not (ws.inbox / c).is_dir()]:
                del ws.cases[cid]
                self.jobs.bus.publish({"type": "removed", "case_id": cid})

    def _loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(OSError):  # a file mid-copy; try again next tick
                self.scan()
            self._stop.wait(self.interval)
