"""Optional stage-by-stage progress events (used by the web UI's live pipeline view).

The pipeline calls ``progress(stage, status, info)`` at its existing step boundaries. The default is a no-op, so
the CLI and every package hash are unaffected. Info dicts carry counts and identifiers only, never applicant
data.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from formpilot.errors import FormPilotError
from formpilot.redact import scrub

Progress = Callable[[str, str, dict[str, Any]], None]

#: Stage ids in display order. Review stages run on every new case; fill stages after a human approves.
REVIEW_STAGES = ("load_intake", "load_evidence", "normalize", "map_fields", "validate", "coverage", "gate",
                 "package_hash", "publish_review")
FILL_STAGES = ("check_approval", "rehash_inputs", "fill_pdf", "verify_l1", "verify_l2", "verify_l3_pdfium",
               "verify_l3_poppler", "publish_bundle")

#: The four steps the dashboard shows. Every stage belongs to exactly one; "approve" is the human step.
STEPS: dict[str, tuple[str, ...]] = {
    "read": ("load_intake", "load_evidence", "normalize", "map_fields"),
    "check": ("validate", "coverage", "gate", "package_hash", "publish_review"),
    "approve": (),
    "generate": FILL_STAGES,
}


def noop(stage: str, status: str, info: dict[str, Any]) -> None:
    return None


@contextmanager
def stage(progress: Progress | None, name: str) -> Iterator[dict[str, Any]]:
    """Emit ``running`` → ``done`` (with elapsed ms and whatever the body put in the yielded dict) or ``failed``."""
    emit = progress or noop
    info: dict[str, Any] = {}
    emit(name, "running", {})
    start = time.perf_counter()
    try:
        yield info
    except FormPilotError as exc:
        emit(name, "failed", {"ms": round((time.perf_counter() - start) * 1000), "code": exc.code,
                              "error": scrub(exc.message)})
        raise
    except Exception as exc:
        emit(name, "failed", {"ms": round((time.perf_counter() - start) * 1000), "code": type(exc).__name__,
                              "error": scrub(str(exc))[:300]})
        raise
    status = "failed" if info.get("ok") is False else "done"
    emit(name, status, {"ms": round((time.perf_counter() - start) * 1000), **info})
