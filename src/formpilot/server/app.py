"""FastAPI application behind `formpilot serve`."""

from __future__ import annotations

import asyncio
import json
import logging
import queue
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from formpilot import DISCLAIMER, __version__
from formpilot.config import load_manifest
from formpilot.environment import poppler_version
from formpilot.errors import FormPilotError
from formpilot.progress import FILL_STAGES, REVIEW_STAGES, STEPS
from formpilot.publish import verify_bundle
from formpilot.redact import scrub
from formpilot.render import POPPLER_HELP, available_renderers
from formpilot.server.events import EventBus
from formpilot.server.inbox import InboxWatcher
from formpilot.server.jobs import Jobs
from formpilot.server.workspace import DEMO_SET, SCENARIOS, Workspace

STATIC = Path(__file__).parent / "static"

STAGE_LABELS = {
    "load_intake": "Load intake workbook", "load_evidence": "Extract from documents", "normalize": "Normalize & reconcile",
    "map_fields": "Map to form fields", "validate": "Validate (5 rule families)", "coverage": "Coverage check",
    "gate": "Review gate", "package_hash": "Seal review package", "publish_review": "Publish review report",
    "check_approval": "Check approval", "rehash_inputs": "Re-hash inputs vs approval",
    "fill_pdf": "Fill official PDF (incremental)", "verify_l1": "Verify: field values",
    "verify_l2": "Verify: appearance streams", "verify_l3_pdfium": "Verify: render (PDFium)",
    "verify_l3_poppler": "Verify: render (Poppler)", "publish_bundle": "Publish verified bundle",
}


class ApproveBody(BaseModel):
    by: str = Field(min_length=1, max_length=120)
    reviewed: bool
    ack_warnings: bool = False


def create_app(workspace: Path, repo_root: Path, *, watch_interval: float = 1.0,
               start_background: bool = True) -> FastAPI:

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # harmless notices while decrypting the official PDF
    ws = Workspace(workspace, repo_root)
    bus = EventBus()
    jobs = Jobs(ws, bus)
    watcher = InboxWatcher(ws, jobs, interval=watch_interval)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if start_background:
            jobs.start()
            watcher.start()
        yield
        watcher.stop()
        jobs.stop()

    app = FastAPI(title="FormPilot", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.ws, app.state.jobs, app.state.watcher, app.state.bus = ws, jobs, watcher, bus

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next: Any) -> Response:
        """Block cross-site requests from other pages open in the same browser (CSRF). Non-browser clients send
        no Origin header and are allowed, since the server only listens on 127.0.0.1."""
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin is not None and origin.rstrip("/") != f"{request.url.scheme}://{request.url.netloc}":
                return JSONResponse({"code": "CROSS_ORIGIN_REFUSED", "message": "cross-origin request refused"},
                                    status_code=403)
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.exception_handler(FormPilotError)
    async def fp_error(_: Request, exc: FormPilotError) -> JSONResponse:
        return JSONResponse({"code": exc.code, "message": scrub(exc.message)}, status_code=409)

    def case_or_404(case_id: str) -> Any:
        case = ws.cases.get(case_id)
        if case is None:
            raise HTTPException(404, "no such case")
        return case

    # ------------------------------------------------------------------ pages
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.mount("/files", StaticFiles(directory=ws.out), name="files")  # read-only; traversal-safe

    # ------------------------------------------------------------------ read
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        renderers = sorted(available_renderers())
        form = load_manifest(repo_root).forms[0]
        edition = next(e for e in form.editions if e.edition_id == form.default_edition)
        return {
            "version": __version__, "renderers": renderers, "poppler": poppler_version(),
            "can_generate": len(renderers) >= 2, "poppler_help": None if len(renderers) >= 2 else POPPLER_HELP,
            "form": {"id": form.id, "name": form.name, "edition": edition.edition_id,
                     "edition_date": edition.edition_date, "official": edition.official},
            "workspace": str(ws.root), "inbox": str(ws.inbox), "disclaimer": DISCLAIMER,
            "stages": {"review": list(REVIEW_STAGES), "fill": [s for s in FILL_STAGES]}, "labels": STAGE_LABELS,
            "steps": {k: list(v) for k, v in STEPS.items()},
            "scenarios": {k: {"title": v[0], "story": v[3]} for k, v in SCENARIOS.items()},
        }

    @app.get("/api/cases")
    async def cases() -> dict[str, Any]:
        recent = [e for e in bus.recent() if e["type"] in {"case", "note"} or e.get("status") == "failed"]
        return {"cases": ws.snapshots(), "busy": not jobs.idle(), "recent": recent[-60:]}

    @app.get("/api/cases/{case_id}/verify")
    async def verify(case_id: str) -> dict[str, Any]:
        case = case_or_404(case_id)
        if not case.bundle_dir:
            raise FormPilotError("NO_BUNDLE", "this case has no verified bundle yet")
        problems = await asyncio.to_thread(verify_bundle, ws.out / case.bundle_dir)
        return {"ok": not problems, "problems": problems, "bundle": case.bundle_dir}

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        q = bus.subscribe()

        async def stream() -> AsyncIterator[bytes]:
            try:
                yield b"retry: 2000\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.to_thread(q.get, True, 10)
                    except queue.Empty:
                        yield b": keep-alive\n\n"
                        continue
                    yield f"id: {event['id']}\ndata: {json.dumps(event)}\n\n".encode()
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ actions
    @app.post("/api/scenarios/{name}")
    async def add_scenario(name: str) -> dict[str, Any]:
        names = list(DEMO_SET) if name == "all" else [name]
        ids = [ws.add_scenario(n) for n in names]
        for cid in ids:
            jobs.enqueue("review", cid)
        return {"cases": ids}

    @app.post("/api/cases")
    async def upload(intake: UploadFile = File(...), evidence: list[UploadFile] | None = None,  # noqa: B008
                     title: str = Form("")) -> dict[str, Any]:
        data = await intake.read()
        ev = [(f.filename or "evidence.yaml", await f.read()) for f in (evidence or [])]
        cid = ws.add_upload(title.strip(), intake.filename or "intake.xlsx", data, ev)
        jobs.enqueue("review", cid)
        return {"case": cid}

    @app.post("/api/cases/{case_id}/approve")
    async def approve(case_id: str, body: ApproveBody) -> dict[str, Any]:
        case_or_404(case_id)
        if not body.reviewed:
            raise FormPilotError("APPROVAL_REFUSED", "confirm that you reviewed the report before approving")
        case = await asyncio.to_thread(jobs.approve, case_id, body.by.strip(), body.ack_warnings)
        return {"case": ws.snapshot(case)}

    @app.post("/api/cases/{case_id}/fill")
    async def generate(case_id: str) -> dict[str, Any]:
        case = case_or_404(case_id)
        if not case.approval:
            raise FormPilotError("NOT_APPROVED", "approve the case before generating the PDF")
        if len(available_renderers()) < 2:
            raise FormPilotError("RENDERER_MISSING", "Poppler's pdftoppm was not found. " + POPPLER_HELP)
        jobs.enqueue("fill", case_id)
        return {"queued": True}

    @app.post("/api/cases/{case_id}/tamper")
    async def tamper(case_id: str) -> dict[str, Any]:
        case = case_or_404(case_id)
        if not case.approval:
            raise FormPilotError("NOT_APPROVED", "tampering only demonstrates something after approval")
        change = await asyncio.to_thread(ws.tamper, case_id)
        with ws.lock:
            case.inputs_changed_after_approval = True
        jobs.publish_case(case)
        bus.publish({"type": "note", "case_id": case_id, "message": f"Intake edited after approval ({change})"})
        if len(available_renderers()) >= 2:
            jobs.enqueue("fill", case_id)  # watch the approval get rejected live
        return {"changed": change}

    @app.post("/api/cases/{case_id}/rereview")
    async def rereview(case_id: str) -> dict[str, Any]:
        case_or_404(case_id)
        jobs.enqueue("review", case_id)
        return {"queued": True}

    return app


class _ClientDisconnectFilter(logging.Filter):
    """Drop asyncio's report of a browser that closed its connection first.

    On Windows the Proactor event loop logs ``ConnectionResetError: [WinError 10054]`` from
    ``_call_connection_lost`` whenever a tab reloads or the live event stream reconnects. Nothing failed, so it is
    noise; every other asyncio error is still shown."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        return not isinstance(exc, ConnectionResetError | ConnectionAbortedError)


def serve(host: str, port: int, workspace: Path, repo_root: Path, open_browser: bool) -> None:
    import threading
    import webbrowser

    import uvicorn

    asyncio_log = logging.getLogger("asyncio")
    if not any(isinstance(f, _ClientDisconnectFilter) for f in asyncio_log.filters):
        asyncio_log.addFilter(_ClientDisconnectFilter())
    app = create_app(workspace, repo_root)
    url = f"http://{host}:{port}/"
    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print(f"FormPilot UI: {url}   (workspace: {workspace.resolve()}; drop intake workbooks into its inbox/)")
    uvicorn.run(app, host=host, port=port, log_level="warning")
