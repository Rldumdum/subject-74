"""Group paragraph Blocks into retrieval chunks without breaking their page provenance."""

from __future__ import annotations

from subject74.domain import Block, ChunkDraft


def chunk_blocks(blocks: list[Block], title: str, target_chars: int = 1400, overlap: int = 1) -> list[ChunkDraft]:
    """Pack consecutive blocks up to ~target_chars. Chunks never span two sections.

    The last `overlap` blocks of a chunk are repeated at the start of the next one (same
    section only) so facts that straddle a boundary are retrievable from either side.
    Every block keeps its own page, so a citation inside a chunk still points at one page.
    """
    chunks: list[ChunkDraft] = []
    current: list[Block] = []
    fresh = 0  # blocks in `current` that are not overlap carry-over

    def emit() -> None:
        if fresh == 0:
            return
        section = current[0].section
        context = f"{title} › {section}" if section else title
        chunks.append(ChunkDraft(ord=len(chunks), context=context, blocks=list(current)))

    for block in blocks:
        size = sum(len(b.text) for b in current)
        section_changed = bool(current) and block.section != current[-1].section
        if section_changed:
            emit()
            current, fresh = [], 0
        elif current and fresh and size + len(block.text) > target_chars:
            emit()
            current, fresh = (current[-overlap:] if overlap else []), 0
        current.append(block)
        fresh += 1
    emit()
    return chunks
