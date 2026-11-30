"""Two independent PDF renderers used for visual verification.

* PDFium (Chromium's PDF engine, via pypdfium2) with its form environment initialised
* Poppler (``pdftoppm``)

The Phase 0 spike showed both draw widget *appearance streams* and neither regenerates them from
``/V`` when ``/NeedAppearances`` is false, so a visible value proves the appearance we wrote is real.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np
import numpy.typing as npt
from PIL import Image

SCALE = 2.0  # 144 dpi
Gray = npt.NDArray[np.uint8]
Renderer = Callable[[Path], list[Gray]]


POPPLER_ENV = "FORMPILOT_PDFTOPPM"
POPPLER_HELP = (
    "Install Poppler and make pdftoppm available: on Windows use `choco install poppler`, `scoop install poppler`, "
    "`conda install -c conda-forge poppler`, or unzip a release from github.com/oschwartz10612/poppler-windows and "
    "add its Library\\bin folder to PATH; on macOS `brew install poppler`; on Debian/Ubuntu "
    "`apt install poppler-utils`. Alternatively set FORMPILOT_PDFTOPPM to the full path of pdftoppm(.exe).")


def pdftoppm_path() -> str | None:
    """The pdftoppm executable: $FORMPILOT_PDFTOPPM if it points to a file, else whatever is on PATH."""
    explicit = os.environ.get(POPPLER_ENV)
    if explicit:
        return explicit if Path(explicit).is_file() else None
    return shutil.which("pdftoppm")


#: PDFium is not thread-safe. The web UI renders on a worker thread, so every call goes through this lock.
_PDFIUM_LOCK = threading.Lock()


def pdfium_lock() -> threading.Lock:
    """The process-wide lock every PDFium call must hold (rendering and text extraction alike)."""
    return _PDFIUM_LOCK


def render_pdfium(path: Path) -> list[Gray]:
    with _PDFIUM_LOCK:
        return _render_pdfium(path)


def _render_pdfium(path: Path) -> list[Gray]:
    import logging

    import pypdfium2 as pdfium

    # PDFium here is built without XFA, so hybrid forms render from their AcroForm layer (which is what we
    # fill and verify). Its "no XFA support" notice is expected and would only confuse operators.
    logging.getLogger("pypdfium2").setLevel(logging.ERROR)
    doc = pdfium.PdfDocument(str(path))
    try:
        doc.init_forms()
        pages = []
        for i in range(len(doc)):
            img = doc[i].render(scale=SCALE, may_draw_forms=True).to_pil().convert("L")
            pages.append(np.asarray(img, dtype=np.uint8).copy())
        return pages
    finally:
        doc.close()


def render_poppler(path: Path) -> list[Gray]:
    exe = pdftoppm_path()
    if exe is None:
        raise RuntimeError("pdftoppm (Poppler) is not installed. " + POPPLER_HELP)
    with tempfile.TemporaryDirectory() as td:
        subprocess.run([exe, "-r", str(int(72 * SCALE)), "-gray", "-png", str(path), f"{td}/p"],  # noqa: S603
                       check=True, capture_output=True)
        files = sorted(Path(td).glob("p-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
        return [np.asarray(Image.open(f).convert("L"), dtype=np.uint8).copy() for f in files]


def available_renderers() -> dict[str, Renderer]:
    out: dict[str, Renderer] = {"pdfium": render_pdfium}
    if pdftoppm_path():
        out["poppler"] = render_poppler
    return out


def to_png(img: Gray, path: Path) -> None:
    Image.fromarray(img).save(path, optimize=True)
