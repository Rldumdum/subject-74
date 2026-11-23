"""Local OCR (RapidOCR / PP-OCRv4 on onnxruntime): image -> positioned lines -> paragraph blocks.

Runs entirely on this machine; models ship inside the rapidocr-onnxruntime wheel.
"""

from __future__ import annotations

import io
import logging
import re
import threading
from dataclasses import dataclass

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 as fractions, top-left origin


@dataclass
class OcrLine:
    text: str
    score: float
    box: Box

    @property
    def height(self) -> float:
        return self.box[3] - self.box[1]


@dataclass
class OcrBlock:
    text: str
    box: Box
    score: float  # mean line confidence


class OcrEngine:
    def __init__(self, min_score: float = 0.5):
        self.min_score = min_score
        self._engine = None
        self._lock = threading.Lock()

    def _get(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            log.info("loading OCR models")
            self._engine = RapidOCR()
        return self._engine

    def read(self, image: Image.Image) -> list[OcrLine]:
        width, height = image.size
        if width < 16 or height < 16:
            return []
        arr = np.array(image.convert("RGB"))
        with self._lock:
            result, _ = self._get()(arr)
        lines: list[OcrLine] = []
        for points, text, score in result or []:
            text = _drop_stray_cjk(str(text).strip())
            if not text or float(score) < self.min_score:
                continue
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            lines.append(
                OcrLine(text, float(score), (min(xs) / width, min(ys) / height, max(xs) / width, max(ys) / height))
            )
        return lines


_CJK = re.compile(r"[　-〿㐀-䶿一-鿿＀-￯]")


def _drop_stray_cjk(text: str) -> str:
    """The bundled model reads Chinese and English; on Latin text it sometimes turns a smudge
    into a stray CJK character. Remove those unless the line is mostly CJK (real Chinese)."""
    cjk = len(_CJK.findall(text))
    if not cjk:
        return text
    if cjk / max(1, len(text.replace(" ", ""))) < 0.5 or len(text.strip()) <= 3:
        text = re.sub(r"\s{2,}", " ", _CJK.sub("", text)).strip()  # stray glyphs, or an isolated fragment
    return text


def is_meaningful(blocks: list[OcrBlock], min_letters: int = 20) -> bool:
    """A photo or drawing with no real text yields a few random letters; don't index that."""
    return sum(1 for b in blocks for ch in b.text if ch.isalpha()) >= min_letters


def group_lines(lines: list[OcrLine]) -> list[OcrBlock]:
    """Cluster OCR lines into paragraph-like blocks, in reading order.

    Two lines belong together when they are stacked closely with horizontal overlap (a
    paragraph) or sit on the same row close together (a line broken by OCR). Separate
    columns and boxes in a diagram stay separate blocks.
    """
    n = len(lines)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        a = lines[i].box
        for j in range(i + 1, n):
            b = lines[j].box
            h = max(1e-6, min(lines[i].height, lines[j].height))
            v_gap = max(a[1], b[1]) - min(a[3], b[3])  # negative when rows overlap
            h_overlap = min(a[2], b[2]) - max(a[0], b[0])
            h_gap = -h_overlap
            stacked = 0 <= v_gap < 0.9 * h and h_overlap > 0.3 * min(a[2] - a[0], b[2] - b[0])
            same_row = v_gap < -0.5 * h and h_gap < 1.5 * h
            if stacked or same_row:
                parent[find(i)] = find(j)

    groups: dict[int, list[OcrLine]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(lines[i])

    blocks: list[OcrBlock] = []
    for members in groups.values():
        blocks.append(
            OcrBlock(
                text=_join_rows(members),
                box=(
                    min(m.box[0] for m in members),
                    min(m.box[1] for m in members),
                    max(m.box[2] for m in members),
                    max(m.box[3] for m in members),
                ),
                score=sum(m.score for m in members) / len(members),
            )
        )
    blocks.sort(key=lambda b: (round(b.box[1], 2), b.box[0]))
    return blocks


def _join_rows(members: list[OcrLine]) -> str:
    members = sorted(members, key=lambda m: (m.box[1] + m.box[3]) / 2)
    rows: list[list[OcrLine]] = []
    for m in members:
        yc = (m.box[1] + m.box[3]) / 2
        if rows:
            last = rows[-1][-1]
            if abs(yc - (last.box[1] + last.box[3]) / 2) < 0.5 * max(m.height, last.height):
                rows[-1].append(m)
                continue
        rows.append([m])
    text = ""
    for row in rows:
        line = " ".join(m.text for m in sorted(row, key=lambda m: m.box[0]))
        if text.endswith("-") and line[:1].islower():
            text = text[:-1] + line  # re-join a hyphenated word
        else:
            text = f"{text} {line}" if text else line
    return text


def to_jpeg(image: Image.Image, max_side: int = 2000, quality: int = 82) -> tuple[bytes, int, int]:
    img = image
    if img.mode not in ("RGB", "L"):
        img = img.convert("L" if img.mode in ("1", "LA", "I", "I;16") else "RGB")
    if max(img.size) > max_side:
        img = img.copy()
        img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), img.size[0], img.size[1]
