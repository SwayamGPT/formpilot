#!/usr/bin/env python3
"""Thin wrapper so the skill can run FormPilot without installing it: `run.py <formpilot args>`."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "src"))

from formpilot.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
