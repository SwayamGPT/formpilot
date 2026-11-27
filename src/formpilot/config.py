"""Locating the project root, the form manifest and the per-edition mapping."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from formpilot.errors import FormPilotError

MAX_YAML_BYTES = 512 * 1024


class FormEdition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    edition_id: str
    official: bool
    file: str
    sha256: str
    page_count: int
    edition_date: str | None
    source: str
    downloaded_at: str | None
    mapping: str
    instructions: dict[str, str] | None = None
    xfa: Literal["none", "hybrid", "hybrid-simulated", "dynamic"]
    compatibility: str
    notes: str | None = None


class FormEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    default_edition: str
    editions: list[FormEdition]
    pending_editions: list[dict[str, str]] = []


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_version: int
    forms: list[FormEntry]

    def edition(self, form_id: str, edition_id: str | None = None) -> tuple[FormEntry, FormEdition]:
        for f in self.forms:
            if f.id == form_id:
                # FORMPILOT_EDITION lets the test suite pin the synthetic fixture edition
                eid = edition_id or os.environ.get("FORMPILOT_EDITION") or f.default_edition
                for e in f.editions:
                    if e.edition_id == eid:
                        return f, e
                raise FormPilotError("UNKNOWN_EDITION", f"{form_id} edition {eid!r} is not in forms/manifest.yaml")
        raise FormPilotError("UNKNOWN_FORM", f"form {form_id!r} is not in forms/manifest.yaml")


def safe_load_yaml(path: Path) -> object:
    """``yaml.safe_load`` with a size cap. Never ``yaml.load``."""
    if path.stat().st_size > MAX_YAML_BYTES:
        raise FormPilotError("INPUT_TOO_LARGE", f"{path.name} exceeds {MAX_YAML_BYTES} bytes")
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def find_root(start: Path | None = None) -> Path:
    env = os.environ.get("FORMPILOT_ROOT")
    if env:
        return Path(env).resolve()
    candidates = [start or Path.cwd(), Path(__file__).resolve().parents[2]]
    for c in candidates:
        for p in [c.resolve(), *c.resolve().parents]:
            if (p / "forms" / "manifest.yaml").is_file():
                return p
    raise FormPilotError("ROOT_NOT_FOUND", "could not find forms/manifest.yaml; run inside the repo or set FORMPILOT_ROOT")


def load_manifest(root: Path) -> Manifest:
    data = safe_load_yaml(root / "forms" / "manifest.yaml")
    return Manifest.model_validate(data)


def resolve_in_root(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if not p.is_relative_to(root.resolve()):
        raise FormPilotError("PATH_OUTSIDE_ROOT", f"{rel!r} resolves outside the project root")
    return p
