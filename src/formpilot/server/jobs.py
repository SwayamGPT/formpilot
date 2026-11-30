"""A single worker thread runs pipeline jobs one at a time (deterministic, no races on the out/ folder)."""

from __future__ import annotations

import queue
import threading
from pathlib import Path
from typing import Any

from formpilot.errors import FormPilotError
from formpilot.pipeline import approve, fill, review
from formpilot.progress import REVIEW_STAGES
from formpilot.redact import scrub
from formpilot.server.events import EventBus
from formpilot.server.workspace import Case, Workspace


class Jobs:
    def __init__(self, ws: Workspace, bus: EventBus) -> None:
        self.ws = ws
        self.bus = bus
        self.queue: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self.pending: set[tuple[str, str]] = set()
        self.thread = threading.Thread(target=self._loop, name="formpilot-jobs", daemon=True)
        self._stopping = threading.Event()

    def start(self) -> None:
        self.thread.start()

    def stop(self, timeout: float = 60) -> None:
        """Finish the current job, skip the rest (they are re-queued on the next start), then stop."""
        self._stopping.set()
        self.queue.put(None)
        if self.thread.is_alive():
            self.thread.join(timeout)

    def idle(self) -> bool:
        return not self.pending

    # ------------------------------------------------------------------ helpers
    def publish_case(self, case: Case) -> None:
        case.touch()
        self.ws.save()
        self.bus.publish({"type": "case", "case": self.ws.snapshot(case)})

    def _progress(self, case: Case) -> Any:
        def emit(stage: str, status: str, info: dict[str, Any]) -> None:
            with self.ws.lock:
                case.stages[stage] = {"status": status, **info}
            self.bus.publish({"type": "stage", "case_id": case.id, "run": case.run, "stage": stage,
                              "status": status, "info": info})
        return emit

    def enqueue(self, kind: str, case_id: str) -> None:
        key = (kind, case_id)
        if key in self.pending:
            return
        self.pending.add(key)
        with self.ws.lock:
            case = self.ws.cases[case_id]
            case.state = "QUEUED" if kind == "review" else case.state
        self.publish_case(case)
        self.queue.put(key)

    # ------------------------------------------------------------------ worker
    def _loop(self) -> None:
        while True:
            item = self.queue.get()
            if item is None or self._stopping.is_set():
                return
            kind, case_id = item
            try:
                if kind == "review":
                    self._review(case_id)
                elif kind == "fill":
                    self._fill(case_id)
            except Exception as exc:  # never let one case kill the worker
                case = self.ws.cases.get(case_id)
                if case is not None:
                    case.state = "FAILED"
                    case.error = {"code": type(exc).__name__, "message": scrub(str(exc))[:400]}
                    self.publish_case(case)
            finally:
                self.pending.discard(item)
                self.bus.publish({"type": "idle" if not self.pending else "busy"})

    def _review(self, case_id: str) -> None:
        ws = self.ws
        case = ws.cases[case_id]
        with ws.lock:
            case.state, case.run, case.stages, case.error = "REVIEWING", "review", {}, None
            case.input_key = ws.input_key(case_id)
            case.inputs_changed_after_approval = False
            case.approval = case.approval_id = case.approved_by = case.bundle_dir = None
        self.publish_case(case)
        try:
            path, pkg = review(ws.intake_of(case_id), ws.evidence_of(case_id), ws.out, root=ws.repo_root,
                               progress=self._progress(case))
        except FormPilotError as exc:
            case.state = "INPUT_ERROR"
            case.error = {"code": exc.code, "message": scrub(exc.message)}
            self.publish_case(case)
            return
        case.package_id = pkg.package_id
        case.review_dir = path.name
        case.state = pkg.body.gate.state.value
        case.counts = dict(pkg.body.gate.counts)
        self.publish_case(case)

    def _fill(self, case_id: str) -> None:
        ws = self.ws
        case = ws.cases[case_id]
        if not case.approval:
            raise FormPilotError("NOT_APPROVED", "approve the case before generating the PDF")
        with ws.lock:
            case.state, case.run, case.error = "GENERATING", "fill", None
            # keep the review stages on the timeline; reset only this phase
            case.stages = {k: v for k, v in case.stages.items() if k in REVIEW_STAGES}
        self.publish_case(case)
        try:
            bundle, _audit = fill(Path(case.approval), ws.out, progress=self._progress(case))
        except FormPilotError as exc:
            case.state = "FAILED"
            case.error = {"code": exc.code, "message": scrub(exc.message)}
            self.publish_case(case)
            return
        case.state = "VERIFIED"
        case.bundle_dir = bundle.name
        self.publish_case(case)

    # ------------------------------------------------------------------ human action (runs on the request thread)
    def approve(self, case_id: str, by: str, ack_warnings: bool) -> Case:
        ws = self.ws
        with ws.lock:
            case = ws.cases[case_id]
            if case.state not in {"READY_FOR_REVIEW", "REVIEW_REQUIRED"} or not case.review_dir:
                raise FormPilotError("APPROVAL_REFUSED", f"a case in state {case.state} cannot be approved")
            if ws.input_key(case_id) != case.input_key:
                raise FormPilotError("APPROVAL_REFUSED", "the intake changed after this review; it is being "
                                     "reviewed again")
        appr = approve(ws.out / case.review_dir / "review.json", by, ack_warnings=ack_warnings)
        with ws.lock:
            case.approval = str(appr)
            case.approval_id = appr.stem
            case.approved_by = by
            case.state = "APPROVED"
        self.publish_case(case)
        return case
