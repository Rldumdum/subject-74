"""Ingestion job handlers: documents and conversation turns both end up as embedded chunks."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import logging
import re
import uuid
from typing import Any
from uuid import UUID

from subject74.adapters.blobstore import LocalBlobStore
from subject74.adapters.embeddings import Embedder
from subject74.db import Database, TenantDB, now, to_vector
from subject74.domain import Block, ChunkDraft
from subject74.ingestion.chunker import chunk_blocks
from subject74.ingestion.parsers import ParseOptions, parse, segment

log = logging.getLogger(__name__)

EMBED_BATCH = 256
INSERT_BATCH = 200


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def unreferenced_blobs(tdb: TenantDB, keys: set[str]) -> list[str]:
    """Of `keys`, those no source or asset in this tenant still points at (safe to delete)."""
    if not keys:
        return []
    used = set(await tdb.assets.distinct("blob_key", {"blob_key": {"$in": list(keys)}}))
    used |= set(await tdb.sources.distinct("blob_key", {"blob_key": {"$in": list(keys)}}))
    return sorted(keys - used)


def memory_source_id(conversation_id: UUID) -> UUID:
    """Each conversation has exactly one memory source; a stable id makes creating it idempotent."""
    return uuid.uuid5(conversation_id, "subject74-memory")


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

    async def ingest_source(self, job: dict[str, Any]) -> None:
        tenant_id: UUID = job["tenant_id"]
        source_id = UUID(job["payload"]["source_id"])
        tdb = self.db.tenant(tenant_id)
        src = await tdb.sources.find_one_and_update(
            {"_id": source_id},
            {"$set": {"status": "processing", "error": None, "updated_at": now()}},
            projection={"kind": 1, "title": 1, "blob_key": 1},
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
            truncated = getattr(self.embedder, "truncated", None)
            if truncated and (cut := truncated(texts)):
                log.warning(
                    "%s: %d of %d chunks exceed the embedding model's context; their tails are only keyword-searchable",
                    source_id,
                    cut,
                    len(texts),
                )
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
        old_keys = set(await tdb.assets.distinct("blob_key", {"source_id": source_id}))
        # New generation first, then drop the old one: the document stays searchable throughout.
        gen = uuid.uuid4().hex
        await self._insert_chunks(tdb, source_id, src["kind"], chunks, vectors, gen)
        await tdb.chunks.delete_many({"source_id": source_id, "gen": {"$ne": gen}})
        await tdb.pages.delete_many({"source_id": source_id})
        await tdb.assets.delete_many({"source_id": source_id})
        await tdb.pages.insert_many(
            [
                {
                    "source_id": source_id,
                    "page_index": p.index,
                    "page_label": p.label,
                    "char_count": p.char_count,
                    "needs_ocr": p.needs_ocr,
                    "ocr": p.ocr,
                }
                for p in doc.pages
            ]
        )
        await tdb.assets.insert_many(
            [
                {
                    "_id": UUID(a.id),
                    "source_id": source_id,
                    "ord": i,
                    "page_index": a.page_index,
                    "kind": a.kind,
                    "blob_key": asset_keys[a.id],
                    "width": a.width,
                    "height": a.height,
                    "bbox": a.bbox,
                    "ocr_text": a.ocr_text,
                    "ocr_confidence": a.ocr_confidence,
                    "created_at": now(),
                }
                for i, a in enumerate(doc.assets)
            ]
        )
        status, error = "ready", None
        if not chunks:
            status = "failed"
            error = "No text found." + (" The images could not be read by OCR." if needs_ocr else "")
        stats = {
            "pages": len(doc.pages),
            "chunks": len(chunks),
            "needs_ocr_pages": needs_ocr,
            "ocr_pages": ocr_pages,
            "images": len(doc.assets),
            "ocr_chunks": sum(1 for c in chunks if any(b.origin == "ocr" for b in c.blocks)),
        }
        await tdb.sources.update_one(
            {"_id": source_id},
            {
                "$set": {
                    "status": status,
                    "error": error,
                    "title": doc.title,
                    "updated_at": now(),
                    **{f"meta.{k}": v for k, v in stats.items()},
                },
                "$unset": {"meta.progress": ""},
            },
        )
        for key in await unreferenced_blobs(tdb, old_keys - set(asset_keys.values())):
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
        """Copy the parse thread's progress into the source's meta so the UI can show 'Pages 45 / 300'."""
        last = None
        while True:
            await asyncio.sleep(every)
            snapshot = dict(progress)
            if snapshot == last or not snapshot["total"]:
                continue
            last = snapshot
            try:
                await self.db.tenant(tenant_id).sources.update_one(
                    {"_id": source_id, "status": "processing"},
                    {"$set": {"meta.progress": snapshot, "updated_at": now()}},
                )
            except Exception:
                log.warning("could not publish progress for %s", source_id, exc_info=True)

    async def _fail(self, tenant_id: UUID, source_id: UUID, e: Exception) -> None:
        await self.db.tenant(tenant_id).sources.update_one(
            {"_id": source_id},
            {
                "$set": {"status": "failed", "error": f"{type(e).__name__}: {e}"[:1000], "updated_at": now()},
                "$unset": {"meta.progress": ""},
            },
        )

    async def _insert_chunks(
        self, tdb: TenantDB, source_id: UUID, kind: str, chunks: list[ChunkDraft], vectors, gen: str
    ) -> None:
        docs = [
            {
                "_id": uuid.uuid4(),
                "source_id": source_id,
                "source_kind": kind,
                "gen": gen,
                "ord": c.ord,
                "context": c.context,
                "body": c.body,
                "blocks": [b.to_json() for b in c.blocks],
                "embedding": to_vector(v),
                "embed_model": self.embedder.name,
                "meta": c.meta,
                "created_at": now(),
            }
            for c, v in zip(chunks, vectors, strict=True)
        ]
        for i in range(0, len(docs), INSERT_BATCH):
            await tdb.chunks.insert_many(docs[i : i + INSERT_BATCH], ordered=False)

    # ---- conversation memory ---------------------------------------------------------

    async def index_turn(self, job: dict[str, Any]) -> None:
        """Store one exchange as a chunk of the conversation's memory source (the user's words alone
        when the answer was interrupted before it started)."""
        tenant_id: UUID = job["tenant_id"]
        p = job["payload"]
        conversation_id = UUID(p["conversation_id"])
        tdb = self.db.tenant(tenant_id)
        conv = await tdb.conversations.find_one({"_id": conversation_id})
        if conv is None:
            return
        msgs = await tdb.messages.find(
            {"_id": {"$in": [UUID(i) for i in (p["user_message_id"], p.get("assistant_message_id")) if i]}}
        ).to_list()
        user_msg = next((m for m in msgs if m["role"] == "user"), None)
        assistant_msg = next((m for m in msgs if m["role"] == "assistant"), None)
        if user_msg is None:
            return
        # Imported conversations keep the memory source they already had.
        source_id = conv.get("memory_source_id") or memory_source_id(conversation_id)
        await tdb.sources.update_one(
            {"_id": source_id},
            {
                "$setOnInsert": {
                    "owner_id": conv["user_id"],
                    "kind": "conversation",
                    "title": conv["title"],
                    "status": "ready",
                    "error": None,
                    "meta": {"conversation_id": str(conversation_id)},
                    "created_at": now(),
                },
                "$set": {"updated_at": now()},
            },
            upsert=True,
        )
        if conv.get("memory_source_id") != source_id:
            await tdb.conversations.update_one({"_id": conversation_id}, {"$set": {"memory_source_id": source_id}})
        if await tdb.chunks.find_one({"source_id": source_id, "meta.user_message_id": p["user_message_id"]}, {"_id": 1}):
            return  # already indexed (job retried)
        last = await tdb.chunks.find({"source_id": source_id}, {"ord": 1}).sort("ord", -1).limit(1).to_list()
        next_ord = last[0]["ord"] + 1 if last else 0

        when = user_msg["created_at"].strftime("%Y-%m-%d %H:%M UTC")
        blocks = [Block(text=f"[{when}] User: {user_msg['content']}")]
        if assistant_msg is not None:
            reply = re.sub(r"\s?\[\d+\]", "", assistant_msg["content"])  # drop citation markers
            blocks += [Block(text=f"Subject 74: {t}" if i == 0 else t) for i, t in enumerate(segment(reply))]
        chunk = ChunkDraft(
            ord=next_ord,
            context=f"Conversation: {conv['title']} ({user_msg['created_at']:%Y-%m-%d})",
            blocks=blocks,
            meta={
                "conversation_id": str(conversation_id),
                "user_message_id": p["user_message_id"],
                "assistant_message_id": p.get("assistant_message_id"),
                "at": user_msg["created_at"].isoformat(),
                **({"voice": True} if user_msg.get("voice") else {}),
            },
        )
        [vector] = await self.embedder.embed_passages([chunk.embed_text])
        await self._insert_chunks(tdb, source_id, "conversation", [chunk], [vector], gen="memory")

    # ---- maintenance -----------------------------------------------------------------

    async def backfill_memory(self) -> int:
        """Index every recorded turn that isn't in memory yet (all tenants), e.g. questions whose
        answer was interrupted before this was handled. Runs index_turn inline; returns turns indexed."""
        done = 0
        async for tenant in self.db.tenants.find({}, {"_id": 1}):
            tdb = self.db.tenant(tenant["_id"])
            indexed = set(await tdb.chunks.distinct("meta.user_message_id", {"source_kind": "conversation"}))
            async for conv in tdb.conversations.find({}, {"_id": 1}):
                msgs = await tdb.messages.find({"conversation_id": conv["_id"]}, {"role": 1}).sort("created_at", 1).to_list()
                for i, m in enumerate(msgs):
                    if m["role"] != "user" or str(m["_id"]) in indexed:
                        continue
                    reply = msgs[i + 1] if i + 1 < len(msgs) and msgs[i + 1]["role"] == "assistant" else None
                    await self.index_turn(
                        {
                            "tenant_id": tenant["_id"],
                            "payload": {
                                "conversation_id": str(conv["_id"]),
                                "user_message_id": str(m["_id"]),
                                "assistant_message_id": str(reply["_id"]) if reply else None,
                            },
                        }
                    )
                    done += 1
        return done

    async def reembed_all(self, batch: int = 128, log_every: int = 1000) -> int:
        """Re-embed every chunk (all tenants) with the configured model, from its stored text."""
        coll = self.db.mdb.chunks
        done = 0
        last_id = None
        while True:
            flt = {"_id": {"$gt": last_id}} if last_id else {}
            docs = await coll.find(flt, {"context": 1, "body": 1}).sort("_id", 1).limit(batch).to_list()
            if not docs:
                break
            texts = [f"{d['context']}\n\n{d['body']}" if d.get("context") else d["body"] for d in docs]
            vectors = await self.embedder.embed_passages(texts)
            for d, v in zip(docs, vectors, strict=True):
                await coll.update_one(
                    {"_id": d["_id"]}, {"$set": {"embedding": to_vector(v), "embed_model": self.embedder.name}}
                )
            done += len(docs)
            last_id = docs[-1]["_id"]
            if done % log_every < batch:
                log.info("re-embedded %d chunks", done)
        await self.db.set_embedding_model()
        return done
