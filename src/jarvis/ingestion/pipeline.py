"""Ingestion job handlers: documents and conversation turns both end up as embedded chunks."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import logging
import re
from uuid import UUID

import asyncpg

from jarvis.adapters.blobstore import LocalBlobStore
from jarvis.adapters.embeddings import Embedder
from jarvis.db import Database
from jarvis.domain import Block, ChunkDraft
from jarvis.ingestion.chunker import chunk_blocks
from jarvis.ingestion.parsers import ParseOptions, parse, segment

log = logging.getLogger(__name__)

EMBED_BATCH = 256


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def unreferenced_blobs(conn: asyncpg.Connection, keys: set[str]) -> list[str]:
    """Of `keys`, those no source or asset in this tenant still points at (safe to delete)."""
    if not keys:
        return []
    used = await conn.fetch(
        "select blob_key from assets where blob_key = any($1::text[])"
        " union select blob_key from sources where blob_key = any($1::text[])",
        list(keys),
    )
    return sorted(keys - {r["blob_key"] for r in used})

_INSERT_CHUNK = """
insert into chunks (tenant_id, source_id, source_kind, ord, context, body, blocks, embedding, embed_model, meta)
values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
"""


class IngestionPipeline:
    def __init__(
        self,
        db: Database,
        blobs: LocalBlobStore,
        embedder: Embedder,
        chunk_target_chars: int = 1400,
        parse_options: ParseOptions | None = None,
    ):
        self.db = db
        self.blobs = blobs
        self.embedder = embedder
        self.chunk_target_chars = chunk_target_chars
        self.parse_options = parse_options or ParseOptions()

    # ---- documents -------------------------------------------------------------------

    async def ingest_source(self, job: asyncpg.Record) -> None:
        tenant_id: UUID = job["tenant_id"]
        source_id = UUID(job["payload"]["source_id"])
        async with self.db.tenant(tenant_id) as conn:
            src = await conn.fetchrow(
                "update sources set status = 'processing', error = null, updated_at = now() where id = $1"
                " returning id, kind, title, blob_key",
                source_id,
            )
        if src is None:
            log.info("source %s no longer exists; skipping", source_id)
            return
        progress = {"stage": "reading", "done": 0, "total": 0}

        def report(stage: str, done: int, total: int) -> None:  # called from the parse thread
            progress.update(stage=stage, done=done, total=total)

        reporter = asyncio.create_task(self._publish_progress(tenant_id, source_id, progress))
        try:
            path = self.blobs.path(src["blob_key"])
            opts = dataclasses.replace(self.parse_options, progress=report)
            doc = await asyncio.to_thread(parse, path, src["kind"], src["title"], opts)
            chunks = chunk_blocks(doc.blocks, doc.title, self.chunk_target_chars)
            texts = [c.embed_text for c in chunks]
            vectors = []
            for start in range(0, len(texts), EMBED_BATCH):  # batches, so big documents show progress
                vectors += await self.embedder.embed_passages(texts[start : start + EMBED_BATCH])
                report("embedding", min(start + EMBED_BATCH, len(texts)), len(texts))
            asset_keys = {}
            for a in doc.assets:  # content-addressed, so re-ingesting rewrites identical files
                key = self.blobs.key_for(tenant_id, hashlib.sha256(a.data).hexdigest(), a.ext)
                self.blobs.put(key, a.data)
                asset_keys[a.id] = key
        except Exception as e:
            await _stop(reporter)
            await self._fail(tenant_id, source_id, e)
            raise
        await _stop(reporter)

        needs_ocr = [p.index for p in doc.pages if p.needs_ocr]
        ocr_pages = [p.index for p in doc.pages if p.ocr]
        async with self.db.tenant(tenant_id) as conn:
            old_keys = {r["blob_key"] for r in await conn.fetch("select blob_key from assets where source_id = $1", source_id)}
            await conn.execute("delete from chunks where source_id = $1", source_id)
            await conn.execute("delete from pages where source_id = $1", source_id)
            await conn.execute("delete from assets where source_id = $1", source_id)
            await conn.executemany(
                "insert into pages (tenant_id, source_id, page_index, page_label, char_count, needs_ocr, ocr)"
                " values ($1, $2, $3, $4, $5, $6, $7)",
                [(tenant_id, source_id, p.index, p.label, p.char_count, p.needs_ocr, p.ocr) for p in doc.pages],
            )
            await conn.executemany(
                "insert into assets (id, tenant_id, source_id, page_index, kind, blob_key, width, height, bbox,"
                " ocr_text, ocr_confidence) values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)",
                [
                    (
                        UUID(a.id),
                        tenant_id,
                        source_id,
                        a.page_index,
                        a.kind,
                        asset_keys[a.id],
                        a.width,
                        a.height,
                        a.bbox,
                        a.ocr_text,
                        a.ocr_confidence,
                    )
                    for a in doc.assets
                ],
            )
            await self._insert_chunks(conn, tenant_id, source_id, src["kind"], chunks, vectors)
            status, error = "ready", None
            if not chunks:
                status = "failed"
                error = "No text found." + (" The images could not be read by OCR." if needs_ocr else "")
            await conn.execute(
                "update sources set status = $2, error = $3, title = $4, updated_at = now(),"
                " meta = (meta - 'progress') || $5 where id = $1",
                source_id,
                status,
                error,
                doc.title,
                {
                    "pages": len(doc.pages),
                    "chunks": len(chunks),
                    "needs_ocr_pages": needs_ocr,
                    "ocr_pages": ocr_pages,
                    "images": len(doc.assets),
                    "ocr_chunks": sum(1 for c in chunks if any(b.origin == "ocr" for b in c.blocks)),
                },
            )
            orphaned = await unreferenced_blobs(conn, old_keys - set(asset_keys.values()))
        for key in orphaned:
            self.blobs.delete(key)
        log.info(
            "ingested %s: %d pages (%d via OCR), %d images, %d chunks",
            source_id,
            len(doc.pages),
            len(ocr_pages),
            len(doc.assets),
            len(chunks),
        )

    async def _publish_progress(self, tenant_id: UUID, source_id: UUID, progress: dict, every: float = 2.0) -> None:
        """Copy the parse thread's progress into sources.meta so the UI can show 'Pages 45 / 300'."""
        last = None
        while True:
            await asyncio.sleep(every)
            snapshot = dict(progress)
            if snapshot == last or not snapshot["total"]:
                continue
            last = snapshot
            try:
                async with self.db.tenant(tenant_id) as conn:
                    await conn.execute(
                        "update sources set meta = meta || $2, updated_at = now() where id = $1 and status = 'processing'",
                        source_id,
                        {"progress": snapshot},
                    )
            except Exception:
                log.warning("could not publish progress for %s", source_id, exc_info=True)

    async def _fail(self, tenant_id: UUID, source_id: UUID, e: Exception) -> None:
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute(
                "update sources set status = 'failed', error = $2, updated_at = now(), meta = meta - 'progress'"
                " where id = $1",
                source_id,
                f"{type(e).__name__}: {e}"[:1000],
            )

    async def _insert_chunks(self, conn, tenant_id, source_id, kind, chunks: list[ChunkDraft], vectors) -> None:
        await conn.executemany(
            _INSERT_CHUNK,
            [
                (
                    tenant_id,
                    source_id,
                    kind,
                    c.ord,
                    c.context,
                    c.body,
                    [b.to_json() for b in c.blocks],
                    v,
                    self.embedder.name,
                    c.meta,
                )
                for c, v in zip(chunks, vectors, strict=True)
            ],
        )

    # ---- conversation memory ---------------------------------------------------------

    async def index_turn(self, job: asyncpg.Record) -> None:
        """Store one user/assistant exchange as a chunk of the conversation's memory source."""
        tenant_id: UUID = job["tenant_id"]
        p = job["payload"]
        conversation_id = UUID(p["conversation_id"])
        async with self.db.tenant(tenant_id) as conn:
            conv = await conn.fetchrow(
                "select id, user_id, title, memory_source_id from conversations where id = $1 for update",
                conversation_id,
            )
            if conv is None:
                return
            rows = await conn.fetch(
                "select id, role, content, created_at from messages where id = any($1::uuid[]) order by created_at",
                [p["user_message_id"], p["assistant_message_id"]],
            )
            if len(rows) != 2:
                return
            source_id = conv["memory_source_id"]
            if source_id is None:
                source_id = await conn.fetchval(
                    "insert into sources (tenant_id, owner_id, kind, title, status, meta)"
                    " values ($1, $2, 'conversation', $3, 'ready', $4) returning id",
                    tenant_id,
                    conv["user_id"],
                    conv["title"],
                    {"conversation_id": str(conversation_id)},
                )
                await conn.execute(
                    "update conversations set memory_source_id = $2 where id = $1", conversation_id, source_id
                )
            already = await conn.fetchval(
                "select 1 from chunks where source_id = $1 and meta->>'user_message_id' = $2",
                source_id,
                p["user_message_id"],
            )
            if already:
                return
            next_ord = await conn.fetchval(
                "select coalesce(max(ord) + 1, 0) from chunks where source_id = $1", source_id
            )

            user_msg = next((r for r in rows if r["role"] == "user"), None)
            assistant_msg = next((r for r in rows if r["role"] == "assistant"), None)
            if user_msg is None or assistant_msg is None:
                return
            when = user_msg["created_at"].strftime("%Y-%m-%d %H:%M UTC")
            blocks = [Block(text=f"[{when}] User: {user_msg['content']}")]
            reply = re.sub(r"\s?\[\d+\]", "", assistant_msg["content"])  # drop citation markers
            blocks += [Block(text=f"Jarvis: {t}" if i == 0 else t) for i, t in enumerate(segment(reply))]
            chunk = ChunkDraft(
                ord=next_ord,
                context=f"Conversation: {conv['title']} ({user_msg['created_at']:%Y-%m-%d})",
                blocks=blocks,
                meta={
                    "conversation_id": str(conversation_id),
                    "user_message_id": p["user_message_id"],
                    "assistant_message_id": p["assistant_message_id"],
                    "at": user_msg["created_at"].isoformat(),
                },
            )
            [vector] = await self.embedder.embed_passages([chunk.embed_text])
            await self._insert_chunks(conn, tenant_id, source_id, "conversation", [chunk], [vector])
            await conn.execute("update sources set updated_at = now() where id = $1", source_id)
