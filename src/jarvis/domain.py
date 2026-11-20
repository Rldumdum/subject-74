"""Plain data types shared across layers. No I/O here."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID


@dataclass(frozen=True)
class User:
    id: UUID
    tenant_id: UUID
    email: str
    role: str


@dataclass
class Block:
    """Smallest citable unit: a paragraph-sized piece of text with its location."""

    text: str
    page_index: int | None = None  # 0-based physical page
    page_label: str | None = None  # printed label ("iv", "12"); falls back to page_index+1
    section: str | None = None
    origin: str = "text"  # "text" (PDF text layer / file) or "ocr"
    bbox: list[float] | None = None  # [x0, y0, x1, y1] as fractions of the page/image, top-left origin
    asset_id: str | None = None  # image this text was read from

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"text": self.text, "page_index": self.page_index, "page_label": self.page_label}
        if self.origin != "text":
            out["origin"] = self.origin
        if self.bbox:
            out["bbox"] = [round(v, 4) for v in self.bbox]
        if self.asset_id:
            out["asset_id"] = self.asset_id
        return out


@dataclass
class PageInfo:
    index: int
    label: str | None
    char_count: int
    needs_ocr: bool = False  # image-only page we could not read
    ocr: bool = False  # page text came from OCR


@dataclass
class AssetDraft:
    """An image captured from a document: a scanned page or a figure."""

    id: str
    page_index: int | None
    kind: str  # "page_scan" | "figure"
    data: bytes
    ext: str
    width: int
    height: int
    bbox: list[float] | None = None  # where it sits on the page, as fractions
    ocr_text: str = ""
    ocr_confidence: float | None = None


@dataclass
class ParsedDoc:
    title: str
    blocks: list[Block]
    pages: list[PageInfo] = field(default_factory=list)
    assets: list[AssetDraft] = field(default_factory=list)


@dataclass
class ChunkDraft:
    ord: int
    context: str  # "Title › Section" header, used for embedding + keyword search
    blocks: list[Block]
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def body(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)

    @property
    def embed_text(self) -> str:
        return f"{self.context}\n\n{self.body}" if self.context else self.body


@dataclass
class Retrieved:
    chunk_id: UUID
    source_id: UUID
    source_kind: str
    source_title: str
    context: str
    body: str
    blocks: list[dict[str, Any]]
    meta: dict[str, Any]
    score: float


def page_indexes(blocks: list[dict[str, Any]]) -> list[int]:
    """0-based physical pages, for opening the right page in a viewer."""
    return list(dict.fromkeys(b["page_index"] for b in blocks if b.get("page_index") is not None))


def regions(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Exact areas to highlight (OCR'd text knows where it sits on the page/image)."""
    return [{"page_index": b.get("page_index"), "bbox": b["bbox"]} for b in blocks if b.get("bbox")]


def page_ref(block: dict[str, Any]) -> str | None:
    if block.get("page_label"):
        return str(block["page_label"])
    if block.get("page_index") is not None:
        return str(block["page_index"] + 1)
    return None
