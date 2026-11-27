"""Typed parsing of raw cell / YAML values. Parse failures are returned, never raised,
so they become cell-referenced structural validation errors instead of crashes."""

from __future__ import annotations

import datetime as dt
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from formpilot.models import Scalar

ValueType = Literal["string", "date", "integer", "boolean", "enum", "multi_enum"]


class KeySpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    label: str
    type: ValueType
    values: list[str] | None = None
    sensitive: bool = False


_DATE_PATTERNS = (
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})$"), (1, 2, 3)),
    (re.compile(r"^(\d{2})/(\d{2})/(\d{4})$"), (3, 1, 2)),
)


def parse_value(spec: KeySpec, raw: object) -> tuple[Scalar, str | None]:
    """Return (normalized value, error message or None). Empty input -> (None, None)."""
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return None, None
    if spec.type == "date":
        if isinstance(raw, dt.datetime):
            return raw.date().isoformat(), None
        if isinstance(raw, dt.date):
            return raw.isoformat(), None
        s = str(raw).strip()
        for rx, (yi, mi, di) in _DATE_PATTERNS:
            m = rx.match(s)
            if m:
                try:
                    return dt.date(int(m.group(yi)), int(m.group(mi)), int(m.group(di))).isoformat(), None
                except ValueError:
                    return s, f"'{s}' is not a real calendar date"
        return s, f"'{s}' is not a date in YYYY-MM-DD or MM/DD/YYYY format"
    if spec.type == "integer":
        if isinstance(raw, bool):
            return str(raw), "expected a whole number"
        if isinstance(raw, int):
            return raw, None
        if isinstance(raw, float) and raw.is_integer():
            return int(raw), None
        s = str(raw).strip()
        return (int(s), None) if re.fullmatch(r"-?\d+", s) else (s, f"'{s}' is not a whole number")
    if spec.type == "boolean":
        if isinstance(raw, bool):
            return raw, None
        s = str(raw).strip().lower()
        if s in {"yes", "y", "true"}:
            return True, None
        if s in {"no", "n", "false"}:
            return False, None
        return str(raw), f"'{raw}' is not Yes or No"
    if spec.type == "enum":
        s = str(raw).strip()
        allowed = spec.values or []
        for a in allowed:
            if s.lower() == a.lower():
                return a, None
        return s, f"'{s}' is not one of: {', '.join(allowed)}"
    if spec.type == "multi_enum":
        parts = [p.strip() for p in str(raw).split(",") if p.strip()]
        allowed = spec.values or []
        out: list[str] = []
        for p in parts:
            match = next((a for a in allowed if a.lower() == p.lower()), None)
            if match is None:
                return str(raw), f"'{p}' is not one of: {', '.join(allowed)}"
            out.append(match)
        return out, None
    # string
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    return str(raw).strip(), None
