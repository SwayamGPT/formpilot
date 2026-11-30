"""Information *extraction* from text-based PDF documents (permanent resident card, marriage certificate, passport).

Deterministic and offline: the PDF's text layer is read with PDFium, a document is recognised by its title, and
each value is found next to (or directly below) its printed label, as declared in
``schemas/document_templates.yaml``. Every value keeps its page and bounding box, so it can be cited and shown.

There is no OCR and no guessing. A scanned (image-only) page, an unknown document, a label that is missing or
printed twice: each becomes an :class:`ExtractionNote` that the validator reports as a warning for a person to
look at, never a silent gap and never a made-up value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from formpilot.config import safe_load_yaml
from formpilot.errors import FormPilotError

MAX_PDF_BYTES = 5_000_000
MAX_PDF_PAGES = 10
FICTIONAL_MARKER = "FICTIONAL"
TEMPLATES_FILE = Path("schemas") / "document_templates.yaml"

_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}
_SPACE = re.compile(r"\s+")


DocType = Literal["permanent_resident_card", "passport", "name_change_document", "birth_certificate", "other"]


class TemplateField(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    key: str
    transform: Literal["none", "date_dd_mon_yyyy"] = "none"


class Template(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: DocType
    title: str
    description: str
    fields: list[TemplateField]


class TemplateFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    templates: list[Template]


def load_templates(root: Path) -> list[Template]:
    try:
        return TemplateFile.model_validate(safe_load_yaml(root / TEMPLATES_FILE)).templates
    except ValidationError as exc:
        raise FormPilotError("TEMPLATE_SCHEMA", f"{TEMPLATES_FILE}: {exc.errors()[0]['loc']}: "
                             f"{exc.errors()[0]['msg']}") from exc


# --------------------------------------------------------------------------- text layout


@dataclass(frozen=True)
class Segment:
    """A run of text on one line, separated from its neighbours by a visible gap."""

    page: int
    text: str
    x0: float
    y0: float  # bottom (PDF points, origin bottom-left)
    x1: float
    y1: float  # top
    chars: tuple[tuple[str, float, float, float, float], ...] = ()  # (char, x0, y0, x1, y1), for sub-boxes

    @property
    def bbox(self) -> list[float]:
        return [round(self.x0, 1), round(self.y0, 1), round(self.x1, 1), round(self.y1, 1)]


def _norm(s: str) -> str:
    return _SPACE.sub(" ", s).strip().casefold()


def read_segments(path: Path) -> tuple[list[Segment], int]:
    """Text segments of every page, in reading order, plus the page count. Needs no rendering."""
    import pypdfium2 as pdfium

    from formpilot.render import pdfium_lock

    segments: list[Segment] = []
    with pdfium_lock():
        doc = pdfium.PdfDocument(str(path))
        try:
            pages = len(doc)
            for pno in range(pages):
                page = doc[pno]
                tp = page.get_textpage()
                try:
                    chars = []
                    for i in range(tp.count_chars()):
                        ch = tp.get_text_range(i, 1)
                        if not ch or ch in "\r\n":
                            continue
                        # loose boxes span the advance width and the font's ascent/descent, so letters in a word
                        # touch and only real spaces or layout gaps separate text
                        x0, y0, x1, y1 = tp.get_charbox(i, loose=True)
                        chars.append((ch, x0, y0, x1, y1))
                finally:
                    tp.close()
                segments.extend(_group(chars, pno + 1))
        finally:
            doc.close()
    return segments, pages


def _group(chars: list[tuple[str, float, float, float, float]], page: int) -> list[Segment]:
    """Group characters into lines (same baseline) and lines into segments, split where the gap between two
    characters is wider than about one character height (a layout gap, not a space)."""
    lines: list[list[tuple[str, float, float, float, float]]] = []
    for c in sorted(chars, key=lambda c: (-round(c[2]), c[1])):
        if lines and abs(lines[-1][0][2] - c[2]) <= 2.0:
            lines[-1].append(c)
        else:
            lines.append([c])
    out: list[Segment] = []
    for line in lines:
        line.sort(key=lambda c: c[1])
        cur: list[tuple[str, float, float, float, float]] = []
        for c in line:
            if cur and c[1] - cur[-1][3] > 0.9 * max(cur[-1][4] - cur[-1][2], c[4] - c[2], 1.0):
                out.append(_segment(cur, page))
                cur = []
            cur.append(c)
        if cur:
            out.append(_segment(cur, page))
    return [s for s in out if s.text]


def _segment(chars: list[tuple[str, float, float, float, float]], page: int) -> Segment:
    ink = [c for c in chars if not c[0].isspace()] or chars
    return Segment(page=page, text=_SPACE.sub(" ", "".join(c[0] for c in chars)).strip(), x0=min(c[1] for c in ink),
                   y0=min(c[2] for c in ink), x1=max(c[3] for c in ink), y1=max(c[4] for c in ink),
                   chars=tuple(chars))


def _tail_box(seg: Segment, skip: int) -> list[float]:
    """Box of the segment's text after its first ``skip`` non-space characters (the value in "Label: value")."""
    seen, rest = 0, []
    for c in seg.chars:
        if seen >= skip and not c[0].isspace():
            rest.append(c)
        if not c[0].isspace():
            seen += 1
    if not rest:
        return seg.bbox
    return [round(min(c[1] for c in rest), 1), round(min(c[2] for c in rest), 1),
            round(max(c[3] for c in rest), 1), round(max(c[4] for c in rest), 1)]


# --------------------------------------------------------------------------- extraction


@dataclass(frozen=True)
class Extracted:
    key: str
    text: str  # as printed
    value: str  # after the template transform, before typed parsing
    page: int
    bbox: list[float]
    label: str
    placement: Literal["right_of_label", "below_label"]


@dataclass
class DocumentResult:
    filename: str
    pages: int
    doc_type: DocType | None
    description: str | None
    values: list[Extracted] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)  # (message, action)


def _transform(kind: str, text: str) -> str | None:
    if kind == "date_dd_mon_yyyy":
        m = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", text.strip())
        if not m or m.group(2).upper() not in _MONTHS:
            return None
        return f"{m.group(3)}-{_MONTHS[m.group(2).upper()]:02d}-{int(m.group(1)):02d}"
    return text.strip()


def _label_hits(segments: list[Segment], label: str) -> list[tuple[Segment, str | None]]:
    """Segments that *are* the label, or start with "label:" followed by the value in the same run."""
    want = _norm(label)
    hits: list[tuple[Segment, str | None]] = []
    for s in segments:
        t = _norm(s.text)
        if t in (want, want + ":"):
            hits.append((s, None))
        elif t.startswith(want + ":") and len(t) > len(want) + 1:
            hits.append((s, s.text.strip()[len(label) + 1:].strip()))
    return hits


def _value_for(label_seg: Segment, segments: list[Segment], labels: set[str]) -> tuple[Segment, str] | None:
    """The value printed right of the label (same line), else directly below it. Other labels are never values."""
    segments = [s for s in segments if _norm(s.text).rstrip(":") not in labels]
    height = max(label_seg.y1 - label_seg.y0, 4.0)
    # right of the label means *next to* it: text further along the line is another column's content
    same_line = [s for s in segments if s.page == label_seg.page and s is not label_seg and s.x0 >= label_seg.x1
                 and abs(s.y0 - label_seg.y0) <= 2.0 and s.x0 - label_seg.x1 <= 4.0 * height]
    if same_line:
        return min(same_line, key=lambda s: s.x0), "right_of_label"
    below = [s for s in segments if s.page == label_seg.page and s.y1 <= label_seg.y0 + 0.5
             and label_seg.y0 - s.y1 <= 3.0 * height and abs(s.x0 - label_seg.x0) <= 6.0]
    if below:
        return max(below, key=lambda s: s.y1), "below_label"
    return None


def extract_document(path: Path, templates: list[Template]) -> DocumentResult:
    check_pdf(path)
    segments, pages = read_segments(path)
    if not segments:
        return DocumentResult(filename=path.name, pages=pages, doc_type=None, description=None, notes=[(
            f"{path.name} has no text layer (a scanned image?). FormPilot does not OCR documents.",
            "Provide a text-based PDF, or enter the values in the intake workbook")])
    if not any(FICTIONAL_MARKER in s.text.upper() for s in segments):
        raise FormPilotError("INPUT_REJECTED", f"{path.name}: this demonstration only accepts documents marked "
                             f"{FICTIONAL_MARKER} (no real client documents)")
    first_page = " ".join(_norm(s.text) for s in segments if s.page == 1)
    template = next((t for t in templates if _norm(t.title) in first_page), None)
    if template is None:
        return DocumentResult(filename=path.name, pages=pages, doc_type=None, description=None, notes=[(
            f"{path.name}: document type not recognised, so nothing was extracted from it",
            "Check the document; supported: " + ", ".join(t.description for t in templates))])
    result = DocumentResult(filename=path.name, pages=pages, doc_type=template.type, description=template.description)
    labels = {_norm(f.label) for f in template.fields}
    for tf in template.fields:
        hits = _label_hits(segments, tf.label)
        if not hits:
            result.notes.append((f"{path.name}: label '{tf.label}' not found, so {tf.key.replace('_', ' ')} was not "
                                 "extracted", "Check the document or enter the value in the intake workbook"))
            continue
        if len(hits) > 1:
            result.notes.append((f"{path.name}: label '{tf.label}' appears {len(hits)} times; FormPilot does not "
                                 "guess which one applies", "Check the document and confirm the value by hand"))
            continue
        seg, inline = hits[0]
        if inline is not None:
            text, where, box = inline, "right_of_label", seg
            bbox = _tail_box(seg, len((tf.label + ":").replace(" ", "")))
        else:
            found = _value_for(seg, segments, labels)
            if found is None:
                result.notes.append((f"{path.name}: no value printed next to or below '{tf.label}'",
                                     "Check the document or enter the value in the intake workbook"))
                continue
            box, where = found
            text = box.text
            bbox = box.bbox
        value = _transform(tf.transform, text)
        if value is None:
            result.notes.append((f"{path.name}: '{tf.label}' reads \"{text}\", which is not a date like 01 JAN 1990",
                                 "Check the document"))
            continue
        result.values.append(Extracted(key=tf.key, text=text, value=value, page=seg.page, bbox=bbox,
                                       label=tf.label, placement=where))  # type: ignore[arg-type]
    return result


def check_pdf(path: Path) -> None:
    """Refuse anything that is not a small, unencrypted PDF, before PDFium parses it."""
    size = path.stat().st_size
    if size > MAX_PDF_BYTES:
        raise FormPilotError("INPUT_REJECTED", f"{path.name}: larger than {MAX_PDF_BYTES // 1_000_000} MB")
    with path.open("rb") as fh:
        head = fh.read(1024)
    if b"%PDF-" not in head:
        raise FormPilotError("INPUT_REJECTED", f"{path.name}: not a PDF file")
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise FormPilotError("INPUT_REJECTED", f"{path.name}: encrypted PDFs are not accepted")
        n = len(reader.pages)
    except (PdfReadError, ValueError, KeyError) as exc:
        raise FormPilotError("INPUT_REJECTED", f"{path.name}: unreadable PDF ({type(exc).__name__})") from exc
    if n > MAX_PDF_PAGES:
        raise FormPilotError("INPUT_REJECTED", f"{path.name}: more than {MAX_PDF_PAGES} pages")
