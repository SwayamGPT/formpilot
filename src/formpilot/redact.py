"""PII masking for logs and HTML. Audit JSON keeps real values (it is the record) but is written 0600."""

from __future__ import annotations

import logging
import re

from formpilot.models import Scalar

_A_NUMBER = re.compile(r"\bA-?\s?\d{3}-?\d{3}-?\d{1,3}\b", re.IGNORECASE)
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_LONG_DIGITS = re.compile(r"\b\d{7,}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")


def mask(value: Scalar, keep: int = 2) -> str:
    """'A-000123456' -> '•••••••••56'. Empty stays empty."""
    if value is None or value == "":
        return ""
    s = ", ".join(value) if isinstance(value, list) else str(value)
    if len(s) <= keep:
        return "•" * len(s)
    return "•" * (len(s) - keep) + s[-keep:]


def maybe_mask(key: str | None, value: Scalar, sensitive: frozenset[str], show_pii: bool = False) -> str:
    if value is None:
        return ""
    if show_pii or key is None or key not in sensitive:
        return ", ".join(value) if isinstance(value, list) else str(value)
    return mask(value)


def scrub(text: str) -> str:
    """Best-effort pattern scrub for free text (log lines, exception messages)."""
    text = _A_NUMBER.sub("A-[REDACTED]", text)
    text = _SSN.sub("[REDACTED-SSN]", text)
    text = _EMAIL.sub("[REDACTED-EMAIL]", text)
    return _LONG_DIGITS.sub("[REDACTED-NUMBER]", text)


class RedactingFilter(logging.Filter):
    """Attach to every handler: no log line leaves the process with an unmasked identifier."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub(record.getMessage())
        record.args = ()
        return True
