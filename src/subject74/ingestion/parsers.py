"""File -> ParsedDoc. Each parser emits paragraph-sized Blocks that keep their page location.

PDFs use the text layer where there is one. Image-only pages (scans) are rendered and read
with OCR, figures are captured as images and OCR'd too, and running headers/footers are
removed so they don't pollute every chunk.
"""

from __future__ import annotations

import collections
import io
import logging
import re
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from subject74.domain import AssetDraft, Block, PageInfo, ParsedDoc
from subject74.ingestion.ocr import OcrBlock, OcrEngine, group_lines, is_meaningful, to_jpeg

log = logging.getLogger(__name__)

KIND_BY_EXT = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
}

MAX_BLOCK_CHARS = 700
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_PDFIUM_LOCK = threading.Lock()  # PDFium is not thread-safe


@dataclass
class ParseOptions:
    ocr: OcrEngine | None = None
    render_dpi: int = 200
    figure_min_px: int = 200  # smaller images (logos, icons) are ignored
    figure_min_area: float = 0.02  # fraction of the page
    progress: Callable[[str, int, int], None] | None = None  # (stage, done, total), called from the parse thread

    def report(self, stage: str, done: int, total: int) -> None:
        if self.progress is not None:
            self.progress(stage, done, total)


def kind_for(filename: str) -> str | None:
    return KIND_BY_EXT.get(Path(filename).suffix.lower())


def parse(path: Path, kind: str, title: str, opts: ParseOptions | None = None) -> ParsedDoc:
    opts = opts or ParseOptions()
    if kind == "pdf":
        return parse_pdf(path, title, opts)
    if kind == "docx":
        return parse_docx(path, title, opts)
    if kind == "image":
        return parse_image(path, title, opts)
    if kind in ("text", "markdown"):
        return parse_text(path.read_text(encoding="utf-8", errors="replace"), title, markdown=kind == "markdown")
    raise ValueError(f"unsupported kind: {kind}")


def segment(text: str, max_chars: int = MAX_BLOCK_CHARS) -> list[str]:
    """Split text into paragraph-sized pieces; long paragraphs are split on sentence boundaries."""
    text = text.replace("\r\n", "\n")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # re-join hyphenated line breaks
    out: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = re.sub(r"\s*\n\s*", " ", para).strip()
        para = re.sub(r"[ \t]{2,}", " ", para)
        if not para:
            continue
        if len(para) <= max_chars:
            out.append(para)
            continue
        buf = ""
        for sent in _SENTENCE_END.split(para):
            while len(sent) > max_chars:  # one enormous "sentence": hard split on words
                cut = sent.rfind(" ", 0, max_chars)
                cut = cut if cut > max_chars // 2 else max_chars
                if buf:
                    out.append(buf)
                    buf = ""
                out.append(sent[:cut].strip())
                sent = sent[cut:].strip()
            if buf and len(buf) + 1 + len(sent) > max_chars:
                out.append(buf)
                buf = sent
            else:
                buf = f"{buf} {sent}".strip()
        if buf:
            out.append(buf)
    return out


# ---- running headers / footers ------------------------------------------------------------

_EDGE_LINES = 3


def _norm_line(line: str) -> str:
    """Letters-only signature, so 'Unit I Module 1   5', 'Unit Il Module 363' (OCR) and
    '76English 157:English for the Professions' match their siblings on other pages."""
    s = line.lower()
    s = re.sub(r"\d+", " ", s)
    s = re.sub(r"\b[ivxlcdm]+\b", " ", s)  # roman numerals (unit ii, page iv), incl. OCR's "il"
    return re.sub(r"[^a-z]+", "", s)


def find_boilerplate(page_texts: list[str]) -> set[str]:
    """Normalized lines that repeat at the top/bottom of many pages (headers, footers, page numbers)."""
    counts: collections.Counter[str] = collections.Counter()
    pages_with_text = 0
    for text in page_texts:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if not lines:
            continue
        pages_with_text += 1
        if len(lines) < 4:
            # A page this short has no header/body distinction: its only lines are both "top" and
            # "bottom". Templated pages (forms, worksheets, slides) would otherwise vote their own
            # content in as boilerplate.
            continue
        edges = lines[:_EDGE_LINES] + lines[-_EDGE_LINES:]
        counts.update({_norm_line(ln) for ln in edges if len(ln) <= 120})
    threshold = max(3, int(0.25 * pages_with_text))
    return {ln for ln, c in counts.items() if c >= threshold and len(ln) >= 5}


def _is_boilerplate(line: str, boiler: set[str]) -> bool:
    norm = _norm_line(line)
    return norm in boiler or norm == ""  # empty signature = page number / roman numeral / punctuation only


def strip_boilerplate(text: str, boiler: set[str]) -> str:
    """Remove header lines from the top and footer lines from the bottom.

    Scanning from each edge stops at the first long line (real content). Short lines that aren't
    boilerplate (a section-specific header such as "Appendix 4-1 113") are kept but skipped over.
    """
    lines = text.splitlines()
    idx = [i for i, ln in enumerate(lines) if ln.strip()]
    drop: set[int] = set()
    for edge in (idx[:_EDGE_LINES], list(reversed(idx[-_EDGE_LINES:]))):
        for i in edge:
            if _is_boilerplate(lines[i], boiler):
                drop.add(i)
            elif len(lines[i].strip()) > 40:
                break
    kept = "\n".join(ln for i, ln in enumerate(lines) if i not in drop)
    # Safety net: headers and footers are a small part of a page. If "boilerplate" is most of the
    # page, the detection is wrong for this page, so keep it intact rather than lose content.
    if len(kept.strip()) < 0.4 * len(text.strip()):
        return text
    return kept


# ---- PDF -------------------------------------------------------------------------------------


def parse_pdf(path: Path, title: str, opts: ParseOptions) -> ParsedDoc:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    try:
        labels = list(reader.page_labels)
    except Exception:  # malformed label trees shouldn't fail ingestion
        labels = []
    meta_title = None
    try:
        meta_title = (reader.metadata.title or "").strip() if reader.metadata else None
    except Exception:
        pass

    texts: list[str] = []
    total = len(reader.pages)
    for i, page in enumerate(reader.pages):
        try:
            texts.append(page.extract_text() or "")
        except Exception as e:
            log.warning("text extraction failed on page %s of %s: %s", i, path.name, e)
            texts.append("")
        opts.report("reading", i + 1, total)
    boiler = find_boilerplate(texts)

    doc = ParsedDoc(title=meta_title or title, blocks=[])
    with _PDFIUM_LOCK:
        pdf = _open_pdfium(path)
        try:
            for i, raw_text in enumerate(texts):
                label = labels[i] if i < len(labels) else str(i + 1)
                text = strip_boilerplate(raw_text, boiler)
                images = _image_objects(pdf, i) if pdf is not None else []
                if pdf is None and len(text.strip()) < 25:
                    images = [None] if _pypdf_has_images(reader.pages[i]) else []
                _parse_pdf_page(doc, pdf, i, label, text, images, boiler, opts)
                opts.report("pages", i + 1, total)
        finally:
            if pdf is not None:
                pdf.close()
    return doc


def _parse_pdf_page(doc: ParsedDoc, pdf, i: int, label: str, text: str, images: list, boiler: set[str], opts) -> None:
    scanned = len(text.strip()) < 25 and bool(images)
    if not scanned:
        for piece in segment(text):
            doc.blocks.append(Block(text=piece, page_index=i, page_label=label))

    if opts.ocr is None or pdf is None:
        doc.pages.append(PageInfo(index=i, label=label, char_count=len(text), needs_ocr=scanned))
        return

    figures = [b for b in images if b and _is_figure(b, opts)] if not scanned else []
    if not scanned and not figures:
        doc.pages.append(PageInfo(index=i, label=label, char_count=len(text)))
        return

    page_img = _render(pdf, i, opts.render_dpi)
    if scanned:
        asset_id = str(uuid.uuid4())
        lines = opts.ocr.read(page_img)
        blocks = [b for b in group_lines(lines) if not _is_boilerplate(b.text, boiler)]
        if not is_meaningful(blocks):
            blocks = []  # picture without text: keep the image, don't index noise
        _add_ocr_blocks(doc, blocks, i, label, asset_id, offset=None)
        doc.assets.append(_asset(asset_id, i, "page_scan", page_img, [0.0, 0.0, 1.0, 1.0], blocks))
        chars = sum(len(b.text) for b in blocks)
        # needs_ocr stays False: OCR ran; a page with no text is a picture, not a failure.
        doc.pages.append(PageInfo(index=i, label=label, char_count=chars, ocr=chars > 0))
        return

    W, H = page_img.size
    for fig in figures:
        bbox = fig[:4]
        crop_px = (int(bbox[0] * W), int(bbox[1] * H), int(bbox[2] * W), int(bbox[3] * H))
        crop = page_img.crop(crop_px)
        asset_id = str(uuid.uuid4())
        blocks = group_lines(opts.ocr.read(crop))
        if not is_meaningful(blocks, min_letters=8):
            blocks = []
        _add_ocr_blocks(doc, blocks, i, label, asset_id, offset=bbox)
        doc.assets.append(_asset(asset_id, i, "figure", crop, bbox, blocks))
    doc.pages.append(PageInfo(index=i, label=label, char_count=len(text)))


def _add_ocr_blocks(doc: ParsedDoc, blocks: list[OcrBlock], page_index, label, asset_id: str, offset) -> None:
    """Add OCR'd text; `offset` maps boxes from a cropped figure back to page fractions."""
    for b in blocks:
        box = list(b.box)
        if offset is not None:
            ox0, oy0, ox1, oy1 = offset
            w, h = ox1 - ox0, oy1 - oy0
            box = [ox0 + box[0] * w, oy0 + box[1] * h, ox0 + box[2] * w, oy0 + box[3] * h]
        for piece in segment(b.text):
            doc.blocks.append(
                Block(text=piece, page_index=page_index, page_label=label, origin="ocr", bbox=box, asset_id=asset_id)
            )


def _asset(asset_id: str, page_index, kind: str, image, bbox, blocks: list[OcrBlock]) -> AssetDraft:
    data, w, h = to_jpeg(image)
    return AssetDraft(
        id=asset_id,
        page_index=page_index,
        kind=kind,
        data=data,
        ext="jpg",
        width=w,
        height=h,
        bbox=[round(v, 4) for v in bbox] if bbox else None,
        ocr_text="\n".join(b.text for b in blocks),
        ocr_confidence=round(sum(b.score for b in blocks) / len(blocks), 3) if blocks else None,
    )


def _open_pdfium(path: Path):
    try:
        import pypdfium2 as pdfium

        return pdfium.PdfDocument(str(path))
    except Exception as e:  # unreadable by PDFium: keep the text layer, skip images
        log.warning("PDFium could not open %s (%s); OCR and figures disabled for it", path.name, e)
        return None


def _image_objects(pdf, i: int) -> list[list[float]]:
    """Bounding boxes (page fractions, top-left origin) of images drawn on page i."""
    import pypdfium2.raw as pdfium_c

    page = pdf[i]
    try:
        w, h = page.get_size()
        boxes = []
        for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=3):
            try:
                left, bottom, right, top = obj.get_bounds()
                px_w, px_h = obj.get_px_size()
            except Exception:
                continue
            box = [
                max(0.0, left / w),
                max(0.0, (h - top) / h),
                min(1.0, right / w),
                min(1.0, (h - bottom) / h),
            ]
            if box[2] > box[0] and box[3] > box[1]:
                boxes.append([*box, px_w, px_h])
        return boxes
    finally:
        page.close()


def _is_figure(b: list[float], opts: ParseOptions) -> bool:
    x0, y0, x1, y1, px_w, px_h = b
    return min(px_w, px_h) >= opts.figure_min_px and (x1 - x0) * (y1 - y0) >= opts.figure_min_area


def _render(pdf, i: int, dpi: int):
    page = pdf[i]
    try:
        return page.render(scale=dpi / 72).to_pil()
    finally:
        page.close()


def _pypdf_has_images(page) -> bool:
    try:
        return len(page.images) > 0
    except Exception:
        return False


# ---- images ------------------------------------------------------------------------------------


def parse_image(path: Path, title: str, opts: ParseOptions) -> ParsedDoc:
    """A photo or scan uploaded on its own: OCR the whole image. The original file is the source blob."""
    from PIL import Image, ImageOps

    with Image.open(path) as im:
        img = ImageOps.exif_transpose(im).copy()
    doc = ParsedDoc(title=title, blocks=[])
    blocks = group_lines(opts.ocr.read(img)) if opts.ocr else []
    for b in blocks:
        for piece in segment(b.text):
            doc.blocks.append(Block(text=piece, origin="ocr", bbox=list(b.box)))
    chars = sum(len(b.text) for b in blocks)
    doc.pages.append(PageInfo(index=0, label=None, char_count=chars, needs_ocr=chars == 0, ocr=chars > 0))
    return doc


# ---- DOCX ---------------------------------------------------------------------------------------


def parse_docx(path: Path, title: str, opts: ParseOptions) -> ParsedDoc:
    import docx

    document = docx.Document(str(path))
    blocks: list[Block] = []
    section: str | None = None
    for para in document.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower() if para.style is not None else ""
        if style.startswith("heading") or style == "title":
            section = text
            continue
        blocks.extend(Block(text=p, section=section) for p in segment(text))
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                blocks.append(Block(text=" | ".join(dict.fromkeys(cells)), section=section))

    doc = ParsedDoc(title=title, blocks=blocks)
    if opts.ocr is not None:
        _docx_images(document, doc, opts)
    return doc


def _docx_images(document, doc: ParsedDoc, opts: ParseOptions) -> None:
    from PIL import Image

    seen: set[str] = set()
    for rel in document.part.rels.values():
        if "image" not in rel.reltype or rel.is_external:
            continue
        part = rel.target_part
        if part.partname in seen:
            continue
        seen.add(part.partname)
        try:
            img = Image.open(io.BytesIO(part.blob))
            img.load()
        except Exception:
            continue  # EMF/WMF and other formats Pillow can't read
        if min(img.size) < opts.figure_min_px:
            continue
        asset_id = str(uuid.uuid4())
        blocks = group_lines(opts.ocr.read(img))
        for b in blocks:
            for piece in segment(b.text):
                doc.blocks.append(Block(text=piece, origin="ocr", asset_id=asset_id))
        doc.assets.append(_asset(asset_id, None, "figure", img, None, blocks))


# ---- text / markdown ------------------------------------------------------------------------------


def parse_text(text: str, title: str, markdown: bool = False) -> ParsedDoc:
    blocks: list[Block] = []
    if not markdown:
        return ParsedDoc(title=title, blocks=[Block(text=p) for p in segment(text)])
    section: str | None = None
    for raw in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = raw.strip().split("\n")
        body: list[str] = []
        for line in lines:
            m = re.match(r"^#{1,6}\s+(.*)", line)
            if m:
                if body:
                    blocks.extend(Block(text=p, section=section) for p in segment("\n".join(body)))
                    body = []
                section = m.group(1).strip()
            else:
                body.append(line)
        if body:
            blocks.extend(Block(text=p, section=section) for p in segment("\n".join(body)))
    return ParsedDoc(title=title, blocks=blocks)
