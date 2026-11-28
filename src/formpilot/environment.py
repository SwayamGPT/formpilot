"""Environment fingerprint. Recorded in every package and audit, but deliberately NOT part of
``package_sha256``: a changed environment is a reproducibility warning that forces full
re-verification, not a reason to invalidate the human's approval."""

from __future__ import annotations

import importlib.metadata as md
import platform
import subprocess
from pathlib import Path

from formpilot.integrity import sha256_file

RENDERER_KEYS = ("pypdfium2", "pdfium", "poppler")


def _pkg(name: str) -> str:
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        return "not-installed"


def poppler_version() -> str:
    from formpilot.render import pdftoppm_path

    exe = pdftoppm_path()
    if exe is None:
        return "not-installed"
    proc = subprocess.run([exe, "-v"], capture_output=True, text=True, check=False)  # noqa: S603
    first = (proc.stderr or proc.stdout).strip().splitlines()
    return first[0].replace("pdftoppm version ", "") if first else "unknown"


def pdfium_version() -> str:
    try:
        import pypdfium2 as pdfium

        return str(pdfium.version.PDFIUM_INFO.version)
    except (ImportError, AttributeError):
        return "unknown"


def fingerprint(root: Path) -> dict[str, str]:
    lock = root / "requirements.lock"
    return {
        "python": platform.python_version(),
        "platform": platform.system().lower(),
        "requirements_lock_sha256": sha256_file(lock) if lock.is_file() else "missing",
        "formpilot": _pkg("formpilot") if _pkg("formpilot") != "not-installed" else "source",
        "pypdf": _pkg("pypdf"),
        "openpyxl": _pkg("openpyxl"),
        "pydantic": _pkg("pydantic"),
        "jinja2": _pkg("jinja2"),
        "pypdfium2": _pkg("pypdfium2"),
        "pdfium": pdfium_version(),
        "poppler": poppler_version(),
    }


def compare(approved: dict[str, str], current: dict[str, str]) -> list[dict[str, str]]:
    """List of {component, approved, current, effect} for every difference."""
    out = []
    for k in sorted(set(approved) | set(current)):
        a, c = approved.get(k, "absent"), current.get(k, "absent")
        if a != c:
            effect = "renderer changed: full visual re-verification required" if k in RENDERER_KEYS else \
                "re-verification required"
            out.append({"code": "REPRODUCIBILITY_WARNING", "component": k, "approved": a, "current": c,
                        "effect": effect})
    return out
