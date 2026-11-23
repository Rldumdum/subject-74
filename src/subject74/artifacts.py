"""Files Subject 74 makes in a chat: artifacts (HTML pages, Markdown documents, SVG, code) and PDFs.

The model creates them with the create_artifact / create_pdf tools. Text artifacts live in the
tenant's `artifacts` collection; PDFs are rendered here (fpdf2, from Markdown) and stored in the
blob store. The assistant message that made them lists them, and the web UI shows each as a card
that opens in the side panel (HTML runs in a sandboxed iframe) or downloads through a signed link.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sys
import uuid
from pathlib import Path
from typing import Any
from uuid import UUID

from subject74.adapters.blobstore import LocalBlobStore
from subject74.db import Database, now, out
from subject74.domain import User

log = logging.getLogger(__name__)

TEXT_KINDS = ("html", "markdown", "svg", "code")
KINDS = (*TEXT_KINDS, "pdf")
MAX_CONTENT_CHARS = 1_000_000
EXTENSIONS = {"html": "html", "markdown": "md", "svg": "svg", "pdf": "pdf"}
MEDIA_TYPES = {
    "html": "text/html; charset=utf-8",
    "markdown": "text/markdown; charset=utf-8",
    "svg": "image/svg+xml",
    "code": "text/plain; charset=utf-8",
    "pdf": "application/pdf",
}
CODE_EXTENSIONS = {
    "python": "py", "javascript": "js", "typescript": "ts", "tsx": "tsx", "jsx": "jsx", "json": "json",
    "bash": "sh", "shell": "sh", "powershell": "ps1", "sql": "sql", "css": "css", "yaml": "yaml",
    "go": "go", "rust": "rs", "java": "java", "c": "c", "cpp": "cpp", "csharp": "cs", "php": "php",
    "ruby": "rb", "kotlin": "kt", "swift": "swift", "dart": "dart", "csv": "csv", "toml": "toml",
}  # fmt: skip


def filename_for(title: str, kind: str, language: str | None = None) -> str:
    stem = re.sub(r"[^\w\- ]+", "", title).strip().replace(" ", "-")[:80] or "subject74"
    ext = EXTENSIONS.get(kind) or CODE_EXTENSIONS.get((language or "").lower(), "txt")
    return f"{stem}.{ext}"


class ArtifactService:
    def __init__(self, db: Database, blobs: LocalBlobStore):
        self.db = db
        self.blobs = blobs

    async def create(
        self,
        user: User,
        conversation_id: UUID,
        *,
        title: str,
        kind: str,
        content: str,
        language: str | None = None,
    ) -> dict[str, Any]:
        """Store an artifact. kind "pdf" renders `content` (Markdown) to a PDF file."""
        title = " ".join(title.split())[:200] or "Untitled"
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not content.strip():
            raise ValueError("content is empty")
        if len(content) > MAX_CONTENT_CHARS:
            raise ValueError(f"content is too long (max {MAX_CONTENT_CHARS:,} characters)")
        doc: dict[str, Any] = {
            "_id": uuid.uuid4(),
            "user_id": user.id,
            "conversation_id": conversation_id,
            "title": title,
            "kind": kind,
            "language": (language or "").lower() or None,
            "filename": filename_for(title, kind, language),
            "created_at": now(),
        }
        if kind == "pdf":
            import asyncio

            data = await asyncio.to_thread(render_pdf, title, content)
            key = self.blobs.key_for(user.tenant_id, hashlib.sha256(data).hexdigest(), "pdf")
            self.blobs.put(key, data)
            doc.update(blob_key=key, size=len(data), source_markdown=content)
        else:
            doc.update(content=content, size=len(content.encode()))
        await self.db.tenant(user.tenant_id).artifacts.insert_one(doc)
        log.info("artifact %s (%s, %d bytes): %s", doc["_id"], kind, doc["size"], title)
        return summary(doc)

    async def get(self, user: User, artifact_id: UUID) -> dict[str, Any] | None:
        doc = await self.db.tenant(user.tenant_id).artifacts.find_one(
            {"_id": artifact_id, "user_id": user.id}, {"source_markdown": 0, "blob_key": 0}
        )
        return out(doc) if doc else None

    async def file(self, tenant_id: UUID, artifact_id: UUID) -> tuple[bytes | Path, str, str] | None:
        """(bytes or blob path, filename, media type) for a download."""
        doc = await self.db.tenant(tenant_id).artifacts.find_one({"_id": artifact_id})
        if doc is None:
            return None
        media = MEDIA_TYPES[doc["kind"]]
        if doc["kind"] == "pdf":
            return self.blobs.path(doc["blob_key"]), doc["filename"], media
        return doc["content"].encode(), doc["filename"], media


def summary(doc: dict[str, Any]) -> dict[str, Any]:
    """What a chat message keeps about an artifact."""
    return {
        "id": str(doc["_id"]),
        "title": doc["title"],
        "kind": doc["kind"],
        "language": doc.get("language"),
        "filename": doc["filename"],
        "size": doc["size"],
    }


# ---- PDF ------------------------------------------------------------------------------------

_FONT_SETS = [
    # (regular, bold, italic, bold italic, monospace)
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/ariali.ttf",
     "C:/Windows/Fonts/arialbi.ttf", "C:/Windows/Fonts/consola.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
     "/System/Library/Fonts/Supplemental/Arial Italic.ttf",
     "/System/Library/Fonts/Supplemental/Arial Bold Italic.ttf", "/System/Library/Fonts/Supplemental/Courier New.ttf"),
]  # fmt: skip

_LATIN1 = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "…": "...", "•": "-", "\u00a0": " "})


def _setup_fonts(pdf) -> tuple[str, str, bool]:
    """Register a Unicode font family if the system has one: (body family, code family, unicode?)."""
    for regular, bold, italic, bold_italic, mono in _FONT_SETS:
        if all(Path(f).exists() for f in (regular, bold, italic, bold_italic)):
            pdf.add_font("body", "", regular)
            pdf.add_font("body", "B", bold)
            pdf.add_font("body", "I", italic)
            pdf.add_font("body", "BI", bold_italic)
            code = "body"
            if Path(mono).exists():
                pdf.add_font("mono", "", mono)
                code = "mono"
            return "body", code, True
    log.info("no Unicode TTF font found on %s; PDFs use Helvetica (Latin-1 only)", sys.platform)
    return "helvetica", "courier", False


def _markdown_to_html(markdown: str) -> str:
    from markdown_it import MarkdownIt

    html = MarkdownIt("commonmark", {"html": False}).enable("table").enable("strikethrough").render(markdown)
    # No images: a PDF tool must never read local files or fetch URLs on the server's behalf.
    return re.sub(r"<img\b[^>]*>", "", html)


def render_pdf(title: str, markdown: str) -> bytes:
    """Markdown -> a clean A4 PDF with a title. Falls back to plain text if the HTML layout fails."""
    from fpdf import FPDF
    from fpdf.fonts import TextStyle

    logging.getLogger("fontTools").setLevel(logging.ERROR)  # chatty about font subsetting
    ink, soft = (23, 25, 30), (90, 96, 112)
    has_heading = markdown.lstrip().startswith("# ")

    def build(body_html: str | None) -> bytes:
        pdf = FPDF(format="A4")
        pdf.set_margins(20, 18, 20)
        pdf.set_auto_page_break(True, margin=18)
        pdf.set_title(title)
        pdf.set_creator("Subject 74")
        family, code, unicode_ok = _setup_fonts(pdf)
        fix = (lambda t: t) if unicode_ok else (lambda t: t.translate(_LATIN1).encode("latin-1", "replace").decode("latin-1"))
        pdf.add_page()
        if not has_heading:
            pdf.set_font(family, "B", 18)
            pdf.set_text_color(*ink)
            pdf.multi_cell(0, 9, fix(title))
            pdf.ln(3)
        pdf.set_font(family, "", 11)
        if body_html is not None:
            styles = {
                "h1": TextStyle(font_family=family, font_style="B", font_size_pt=18, color=ink, t_margin=2, b_margin=0),
                "h2": TextStyle(font_family=family, font_style="B", font_size_pt=14, color=ink, t_margin=3, b_margin=0),
                "h3": TextStyle(font_family=family, font_style="B", font_size_pt=12, color=ink, t_margin=2, b_margin=0),
                "blockquote": TextStyle(font_family=family, font_style="I", color=soft, l_margin=6),
                "code": TextStyle(font_family=code),
                "pre": TextStyle(font_family=code, t_margin=2, b_margin=2),
            }
            pdf.write_html(
                fix(body_html),
                font_family=family,
                tag_styles=styles,
                li_prefix_color=soft,
                warn_on_tags_not_matching=False,
            )
        else:
            pdf.multi_cell(0, 6, fix(markdown))
        return bytes(pdf.output())

    try:
        return build(_markdown_to_html(markdown))
    except Exception:
        log.warning("PDF layout failed; writing plain text instead", exc_info=True)
        return build(None)
