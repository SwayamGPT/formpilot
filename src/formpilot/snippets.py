"""Evidence snippets: a small image of the exact place on a document an extracted value was read from.

A citation like ``DOC-001 p.1`` becomes something a reviewer can *see*. The value's box is outlined. Sensitive
values (A-Number, SSN, ...) are pixelated unless unredacted output was explicitly requested.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from formpilot.render import pdfium_lock

SCALE = 3.0
PAD_X, PAD_Y = 36.0, 16.0  # PDF points of context around the value


def render_snippet(pdf: Path, page: int, bbox: list[float], out: Path, *, redact: bool) -> None:
    import pypdfium2 as pdfium

    with pdfium_lock():
        doc = pdfium.PdfDocument(str(pdf))
        try:
            pg = doc[page - 1]
            height = pg.get_height()
            img = pg.render(scale=SCALE).to_pil().convert("RGB")
        finally:
            doc.close()
    x0, y0, x1, y1 = bbox
    box = (int(x0 * SCALE), int((height - y1) * SCALE), int(x1 * SCALE), int((height - y0) * SCALE))
    crop = (max(0, int((x0 - PAD_X) * SCALE)), max(0, int((height - y1 - PAD_Y) * SCALE)),
            min(img.width, int((x1 + PAD_X) * SCALE)), min(img.height, int((height - y0 + PAD_Y) * SCALE)))
    if redact:
        region = img.crop(box)
        small = region.resize((max(1, region.width // 14), max(1, region.height // 14)))
        img.paste(small.resize(region.size, Image.Resampling.NEAREST), box[:2])
    draw = ImageDraw.Draw(img)
    draw.rectangle((box[0] - 4, box[1] - 3, box[2] + 4, box[3] + 3), outline=(47, 79, 214), width=4)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.crop(crop).save(out, optimize=True)
