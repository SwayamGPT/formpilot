"""Two independent PDF renderers used for visual verification.

* PDFium (Chromium's PDF engine, via pypdfium2) with its form environment initialised
* Poppler (``pdftoppm``)

The Phase 0 spike showed both draw widget *appearance streams* and neither regenerates them from
``/V`` when ``/NeedAppearances`` is false, so a visible value proves the appearance we wrote is real.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import numpy as np
import numpy.typing as npt
from PIL import Image

SCALE = 2.0  # 144 dpi
Gray = npt.NDArray[np.uint8]
Renderer = Callable[[Path], list[Gray]]


def render_pdfium(path: Path) -> list[Gray]:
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
    exe = shutil.which("pdftoppm")
    if exe is None:
        raise RuntimeError("pdftoppm (poppler-utils) is not installed")
    with tempfile.TemporaryDirectory() as td:
        subprocess.run([exe, "-r", str(int(72 * SCALE)), "-gray", "-png", str(path), f"{td}/p"],  # noqa: S603
                       check=True, capture_output=True)
        files = sorted(Path(td).glob("p-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
        return [np.asarray(Image.open(f).convert("L"), dtype=np.uint8).copy() for f in files]


def available_renderers() -> dict[str, Renderer]:
    out: dict[str, Renderer] = {"pdfium": render_pdfium}
    if shutil.which("pdftoppm"):
        out["poppler"] = render_poppler
    return out


def to_png(img: Gray, path: Path) -> None:
    Image.fromarray(img).save(path, optimize=True)
