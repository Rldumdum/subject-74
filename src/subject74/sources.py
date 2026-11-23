"""Source management: upload, notes, listing, deletion. Ingestion itself runs in the worker."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from pymongo.errors import DuplicateKeyError

from subject74.adapters.blobstore import LocalBlobStore
from subject74.db import Database, TenantDB, now, out
from subject74.domain import User
from subject74.ingestion.parsers import kind_for
from subject74.ingestion.pipeline import unreferenced_blobs
from subject74.jobs import enqueue

SOURCE_FIELDS = {"kind": 1, "title": 1, "filename": 1, "status": 1, "error": 1, "meta": 1, "created_at": 1, "updated_at": 1}


class UnsupportedFile(ValueError):
    pass


class FileTooLarge(ValueError):
    pass


_COPY_CHUNK = 1024 * 1024


class SourceService:
    def __init__(self, db: Database, blobs: LocalBlobStore):
        self.db = db
        self.blobs = blobs

    async def add_file(self, user: User, filename: str, data: bytes, title: str | None = None) -> dict[str, Any]:
        """Small in-memory content (tests, notes). Large files go through add_stream / add_path."""
        filename, kind = _check_name(filename)
        if not data:
            raise UnsupportedFile("File is empty")
        sha = hashlib.sha256(data).hexdigest()
        return await self._add(user, kind, title or Path(filename).stem, filename, sha, len(data), lambda key: self.blobs.put(key, data))

    async def add_stream(
        self, user: User, filename: str, read: Callable[[int], Awaitable[bytes]], max_bytes: int, title: str | None = None
    ) -> dict[str, Any]:
        """Stream an upload to disk in 1 MB pieces while hashing it, so file size doesn't cost memory."""
        filename, kind = _check_name(filename)
        tmp = self.blobs.temp_path()
        digest, size = hashlib.sha256(), 0
        try:
            with open(tmp, "wb") as f:
                while chunk := await read(_COPY_CHUNK):
                    size += len(chunk)
                    if size > max_bytes:
                        raise FileTooLarge(f"File exceeds {max_bytes // (1024 * 1024)} MB")
                    digest.update(chunk)
                    f.write(chunk)
            if size == 0:
                raise UnsupportedFile("File is empty")
            return await self._add(
                user, kind, title or Path(filename).stem, filename, digest.hexdigest(), size, lambda key: self.blobs.put_file(key, tmp)
            )
        finally:
            tmp.unlink(missing_ok=True)  # already moved into the store, or a rejected/duplicate upload

    async def add_path(self, user: User, path: Path, title: str | None = None) -> dict[str, Any]:
        """Import a file from disk (CLI bulk ingest) without loading it into memory."""
        with open(path, "rb") as f:

            async def read(n: int) -> bytes:
                return f.read(n)

            return await self.add_stream(user, path.name, read, max_bytes=2**62, title=title)

    async def add_note(self, user: User, title: str, text: str) -> dict[str, Any]:
        data = text.encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        return await self._add(user, "markdown", title, None, sha, len(data), lambda key: self.blobs.put(key, data))

    async def _add(
        self, user: User, kind: str, title: str, filename: str | None, sha: str, size: int, store: Callable[[str], None]
    ) -> dict[str, Any]:
        ext = Path(filename).suffix if filename else ".md"
        key = self.blobs.key_for(user.tenant_id, sha, ext)
        tdb = self.db.tenant(user.tenant_id)
        existing = await tdb.sources.find_one({"sha256": sha}, SOURCE_FIELDS)
        if existing:
            return {**out(existing), "duplicate": True}
        store(key)
        doc = {
            "_id": uuid.uuid4(),
            "owner_id": user.id,
            "kind": kind,
            "title": title[:300],
            "filename": filename,
            "sha256": sha,
            "blob_key": key,
            "status": "queued",
            "error": None,
            "meta": {"bytes": size},
            "created_at": now(),
            "updated_at": now(),
        }
        try:
            await tdb.sources.insert_one(doc)
        except DuplicateKeyError:  # same file uploaded concurrently
            existing = await tdb.sources.find_one({"sha256": sha}, SOURCE_FIELDS)
            return {**out(existing), "duplicate": True}
        await enqueue(tdb, "ingest_source", {"source_id": str(doc["_id"])})
        await audit(tdb, user, "source.create", str(doc["_id"]))
        return {**_public(doc), "duplicate": False}

    async def list(self, user: User, kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        flt = {"kind": kind} if kind else {}
        cursor = self.db.tenant(user.tenant_id).sources.find(flt, SOURCE_FIELDS).sort("created_at", -1).limit(limit)
        return [out(d) async for d in cursor]

    async def get(self, user: User, source_id: UUID) -> dict[str, Any] | None:
        return out(await self.db.tenant(user.tenant_id).sources.find_one({"_id": source_id}, SOURCE_FIELDS))

    async def file_info(self, tenant_id: UUID, source_id: UUID) -> dict[str, Any] | None:
        return await self.db.tenant(tenant_id).sources.find_one(
            {"_id": source_id, "blob_key": {"$type": "string"}}, {"kind": 1, "title": 1, "filename": 1, "blob_key": 1}
        )

    async def stats(self, user: User) -> dict[str, int]:
        tdb = self.db.tenant(user.tenant_id)
        return {
            "documents": await tdb.sources.count_documents({"kind": {"$ne": "conversation"}}),
            "conversations": await tdb.sources.count_documents({"kind": "conversation"}),
            "memories": await tdb.chunks.count_documents({"source_kind": "conversation"}),
            "chunks": await tdb.chunks.count_documents({"source_kind": {"$ne": "conversation"}}),
        }

    async def reindex(self, user: User, source_id: UUID) -> dict[str, Any] | None:
        """Re-run ingestion (e.g. after enabling OCR). Old chunks stay searchable until it finishes."""
        tdb = self.db.tenant(user.tenant_id)
        doc = await tdb.sources.find_one_and_update(
            {"_id": source_id, "kind": {"$ne": "conversation"}, "blob_key": {"$type": "string"}},
            {"$set": {"status": "queued", "error": None, "updated_at": now()}},
            projection=SOURCE_FIELDS,
        )
        if doc is None:
            return None
        await enqueue(tdb, "ingest_source", {"source_id": str(source_id)})
        await audit(tdb, user, "source.reindex", str(source_id))
        return out(doc)

    async def assets(self, user: User, source_id: UUID) -> list[dict[str, Any]]:
        cursor = self.db.tenant(user.tenant_id).assets.find(
            {"source_id": source_id},
            {"page_index": 1, "kind": 1, "width": 1, "height": 1, "bbox": 1, "ocr_text": 1, "ocr_confidence": 1, "ord": 1},
        ).sort([("ord", 1)])
        return [out(d, "ord") async for d in cursor]

    async def asset_file(self, tenant_id: UUID, asset_id: UUID) -> str | None:
        doc = await self.db.tenant(tenant_id).assets.find_one({"_id": asset_id}, {"blob_key": 1})
        return doc["blob_key"] if doc else None

    async def delete(self, user: User, source_id: UUID) -> bool:
        """Remove a source with its chunks, pages, captured images and stored file (erasure)."""
        tdb = self.db.tenant(user.tenant_id)
        doc = await tdb.sources.find_one_and_delete({"_id": source_id})
        if doc is None:
            return False
        asset_keys = set(await tdb.assets.distinct("blob_key", {"source_id": source_id}))
        await delete_source_data(tdb, source_id)
        await tdb.conversations.update_many({"memory_source_id": source_id}, {"$set": {"memory_source_id": None}})
        await audit(tdb, user, "source.delete", str(source_id))
        keys = asset_keys | ({doc["blob_key"]} if doc.get("blob_key") else set())
        for key in await unreferenced_blobs(tdb, keys):
            self.blobs.delete(key)
        return True


async def delete_source_data(tdb: TenantDB, source_id: UUID) -> None:
    """Everything derived from a source (the source document itself is removed by the caller)."""
    for coll in (tdb.chunks, tdb.pages, tdb.assets):
        await coll.delete_many({"source_id": source_id})


def _public(doc: dict[str, Any]) -> dict[str, Any]:
    return out({k: v for k, v in doc.items() if k == "_id" or k in SOURCE_FIELDS})


def _check_name(filename: str) -> tuple[str, str]:
    filename = Path(filename).name[:255] or "upload"
    kind = kind_for(filename)
    if kind is None:
        raise UnsupportedFile(f"Unsupported file type: {Path(filename).suffix or filename}")
    return filename, kind


async def audit(tdb: TenantDB, user: User, action: str, target: str | None = None) -> None:
    await tdb.audit_log.insert_one({"user_id": user.id, "action": action, "target": target, "created_at": now()})
