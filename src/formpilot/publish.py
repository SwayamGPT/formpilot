"""Atomic output bundles.

Every output (review or final) is written into ``out/.staging-<id>/``. ``BUNDLE.json`` (hash of
every file, ``status: complete``) is written last, then the directory is renamed into place with a
single ``os.rename``. If anything fails, the staging directory is deleted. A failed run can only
leave ``out/failed-<id>/failure.json``: no PDF, clearly marked FAILED. A directory is a valid
deliverable only if ``verify_bundle`` passes.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import shutil
from pathlib import Path
from types import TracebackType
from typing import Any

from formpilot.errors import FormPilotError
from formpilot.integrity import sha256_file

FILE_MODE = 0o600
DIR_MODE = 0o700


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class Bundle:
    def __init__(self, out_root: Path, final_name: str, kind: str) -> None:
        if "/" in final_name or final_name.startswith("."):
            raise FormPilotError("REFUSED", f"invalid bundle name {final_name!r}")
        out_root.mkdir(parents=True, exist_ok=True)
        self.out_root = out_root
        self.final = out_root / final_name
        self.kind = kind
        self.staging = out_root / f".staging-{secrets.token_hex(6)}"
        self.staging.mkdir(mode=DIR_MODE)
        self.committed = False

    def __enter__(self) -> Bundle:
        return self

    def __exit__(self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None) -> None:
        if not self.committed:
            shutil.rmtree(self.staging, ignore_errors=True)

    def path(self, rel: str) -> Path:
        p = (self.staging / rel).resolve()
        if not p.is_relative_to(self.staging.resolve()):
            raise FormPilotError("REFUSED", f"bundle path escapes staging: {rel}")
        p.parent.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
        return p

    def write_bytes(self, rel: str, data: bytes) -> Path:
        p = self.path(rel)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return p

    def write_text(self, rel: str, text: str) -> Path:
        return self.write_bytes(rel, text.encode("utf-8"))

    def write_json(self, rel: str, obj: Any) -> Path:
        return self.write_text(rel, json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n")

    def commit(self, meta: dict[str, Any]) -> Path:
        if self.final.exists():
            raise FormPilotError("BUNDLE_EXISTS", f"{self.final.name} already exists; outputs are immutable")
        files = []
        for p in sorted(self.staging.rglob("*")):
            if p.is_file():
                os.chmod(p, FILE_MODE)
                files.append({"path": p.relative_to(self.staging).as_posix(), "sha256": sha256_file(p),
                              "bytes": p.stat().st_size})
        manifest = {"bundle": self.final.name, "kind": self.kind, "status": "complete", "created_at": _now(),
                    "files": files, **meta}
        self.write_json("BUNDLE.json", manifest)
        os.rename(self.staging, self.final)  # atomic on the same filesystem
        self.committed = True
        return self.final


def write_failure(out_root: Path, code: str, message: str, details: dict[str, Any] | None = None) -> Path:
    name = f"failed-{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"
    out_root.mkdir(parents=True, exist_ok=True)
    staging = out_root / f".staging-{secrets.token_hex(6)}"
    staging.mkdir(mode=DIR_MODE)
    try:
        payload = {"status": "FAILED", "code": code, "message": message, "details": details or {}, "at": _now(),
                   "note": "No deliverable was produced. Nothing in this directory may be filed."}
        fd = os.open(staging / "failure.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str)
        os.rename(staging, out_root / name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return out_root / name


def verify_bundle(path: Path) -> list[str]:
    """Empty list == valid, complete, untampered bundle."""
    m = path / "BUNDLE.json"
    if not m.is_file():
        return ["BUNDLE.json missing: not a completed bundle"]
    data = json.loads(m.read_text(encoding="utf-8"))
    problems = [] if data.get("status") == "complete" else [f"status is {data.get('status')!r}"]
    listed = set()
    for f in data.get("files", []):
        listed.add(f["path"])
        p = path / f["path"]
        if not p.is_file():
            problems.append(f"missing file {f['path']}")
        elif sha256_file(p) != f["sha256"]:
            problems.append(f"modified file {f['path']}")
    extra = {p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file()} - listed - {"BUNDLE.json"}
    problems += [f"unexpected file {e}" for e in sorted(extra)]
    return problems


def clean(out_root: Path, older_than_days: int) -> list[str]:
    """Retention policy: delete bundles (and abandoned staging dirs) older than N days."""
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=older_than_days)
    removed: list[str] = []
    if not out_root.is_dir():
        return removed
    for d in sorted(out_root.iterdir()):
        if not d.is_dir():
            continue
        mtime = dt.datetime.fromtimestamp(d.stat().st_mtime, dt.UTC)
        if mtime < cutoff and (d.name.startswith((".staging-", "failed-", "review-", "PKG-"))):
            shutil.rmtree(d)
            removed.append(d.name)
    return removed
