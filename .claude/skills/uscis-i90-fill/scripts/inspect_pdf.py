#!/usr/bin/env python3
"""Inventory a form PDF's fields (types, widgets, export values, read-only flags, duplicates).

Usage: inspect_pdf.py <form.pdf> [--json out.json]
Use this when binding the mapping to a new form edition.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "src"))

from formpilot.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["inspect", *sys.argv[1:]]))
