"""A single exception type carrying a stable machine-readable code."""

from __future__ import annotations


class FormPilotError(Exception):
    """Raised for every expected failure. ``code`` is stable and documented (e.g. APPROVAL_INVALIDATED)."""

    def __init__(self, code: str, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details or {}
