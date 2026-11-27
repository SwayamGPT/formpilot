"""Deterministic hashing: canonical JSON, files, and evidence directories."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from formpilot.models import EvidenceFileHash


def canonical_json(obj: Any) -> bytes:
    """Sorted keys, fixed separators, UTF-8, no NaN. Pydantic models are dumped in JSON mode."""
    if isinstance(obj, BaseModel):
        obj = obj.model_dump(mode="json")
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_json(obj: Any) -> str:
    return sha256_bytes(canonical_json(obj))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def evidence_dir_hashes(evidence_dir: Path | None) -> tuple[str, list[EvidenceFileHash]]:
    """Hash the *whole* evidence directory: every regular file, by relative POSIX path.

    Adding, removing, renaming or editing any file changes the result. An absent
    directory hashes as the empty list so "no evidence" is still a pinned state.
    """
    entries: list[EvidenceFileHash] = []
    if evidence_dir is not None:
        base = evidence_dir.resolve()
        for p in sorted(base.rglob("*")):
            if p.is_symlink():
                raise ValueError(f"symlinks are not allowed in the evidence directory: {p.name}")
            if p.is_file():
                entries.append(EvidenceFileHash(path=p.relative_to(base).as_posix(), sha256=sha256_file(p)))
    digest = sha256_json([[e.path, e.sha256] for e in entries])
    return digest, entries
