"""Source management: upload, notes, listing, deletion. Ingestion itself runs in the worker."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from jarvis.adapters.blobstore import LocalBlobStore
from jarvis.db import Database
from jarvis.domain import User
from jarvis.ingestion.parsers import kind_for
from jarvis.ingestion.pipeline import unreferenced_blobs
from jarvis.jobs import enqueue

SOURCE_COLUMNS = "id, kind, title, filename, status, error, meta, created_at, updated_at"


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
            with open(tmp, "wb") as out:
                while chunk := await read(_COPY_CHUNK):
                    size += len(chunk)
                    if size > max_bytes:
                        raise FileTooLarge(f"File exceeds {max_bytes // (1024 * 1024)} MB")
                    digest.update(chunk)
                    out.write(chunk)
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
        async with self.db.tenant(user.tenant_id) as conn:
            existing = await conn.fetchrow(f"select {SOURCE_COLUMNS} from sources where sha256 = $1", sha)
            if existing:
                return {**dict(existing), "duplicate": True}
            store(key)
            row = await conn.fetchrow(
                "insert into sources (tenant_id, owner_id, kind, title, filename, sha256, blob_key, meta)"
                f" values ($1, $2, $3, $4, $5, $6, $7, $8) returning {SOURCE_COLUMNS}",
                user.tenant_id,
                user.id,
                kind,
                title[:300],
                filename,
                sha,
                key,
                {"bytes": size},
            )
            await enqueue(conn, user.tenant_id, "ingest_source", {"source_id": str(row["id"])})
            await audit(conn, user, "source.create", str(row["id"]))
        return {**dict(row), "duplicate": False}

    async def list(self, user: User, kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        async with self.db.tenant(user.tenant_id) as conn:
            rows = await conn.fetch(
                f"select {SOURCE_COLUMNS} from sources where ($1::text is null or kind = $1)"
                " order by created_at desc limit $2",
                kind,
                limit,
            )
        return [dict(r) for r in rows]

    async def get(self, user: User, source_id: UUID) -> dict[str, Any] | None:
        async with self.db.tenant(user.tenant_id) as conn:
            row = await conn.fetchrow(f"select {SOURCE_COLUMNS} from sources where id = $1", source_id)
        return dict(row) if row else None

    async def file_info(self, tenant_id: UUID, source_id: UUID) -> dict[str, Any] | None:
        async with self.db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                "select kind, title, filename, blob_key from sources where id = $1 and blob_key is not null", source_id
            )
        return dict(row) if row else None

    async def stats(self, user: User) -> dict[str, int]:
        async with self.db.tenant(user.tenant_id) as conn:
            row = await conn.fetchrow(
                "select count(*) filter (where kind <> 'conversation') as documents,"
                " count(*) filter (where kind = 'conversation') as conversations,"
                " (select count(*) from chunks where source_kind = 'conversation') as memories,"
                " (select count(*) from chunks where source_kind <> 'conversation') as chunks"
                " from sources"
            )
        return {k: int(v) for k, v in dict(row).items()}

    async def reindex(self, user: User, source_id: UUID) -> dict[str, Any] | None:
        """Re-run ingestion (e.g. after enabling OCR). Old chunks stay searchable until it finishes."""
        async with self.db.tenant(user.tenant_id) as conn:
            row = await conn.fetchrow(
                f"update sources set status = 'queued', error = null, updated_at = now()"
                f" where id = $1 and kind <> 'conversation' and blob_key is not null returning {SOURCE_COLUMNS}",
                source_id,
            )
            if row is None:
                return None
            await enqueue(conn, user.tenant_id, "ingest_source", {"source_id": str(source_id)})
            await audit(conn, user, "source.reindex", str(source_id))
        return dict(row)

    async def assets(self, user: User, source_id: UUID) -> list[dict[str, Any]]:
        async with self.db.tenant(user.tenant_id) as conn:
            rows = await conn.fetch(
                "select id, page_index, kind, width, height, bbox, ocr_text, ocr_confidence from assets"
                " where source_id = $1 order by page_index nulls last, created_at",
                source_id,
            )
        return [dict(r) for r in rows]

    async def asset_file(self, tenant_id: UUID, asset_id: UUID) -> str | None:
        async with self.db.tenant(tenant_id) as conn:
            return await conn.fetchval("select blob_key from assets where id = $1", asset_id)

    async def delete(self, user: User, source_id: UUID) -> bool:
        """Remove a source with its chunks, pages, captured images and stored file (erasure)."""
        async with self.db.tenant(user.tenant_id) as conn:
            asset_keys = {r["blob_key"] for r in await conn.fetch("select blob_key from assets where source_id = $1", source_id)}
            row = await conn.fetchrow("delete from sources where id = $1 returning blob_key", source_id)
            if row is None:
                return False
            await conn.execute(
                "update conversations set memory_source_id = null where memory_source_id = $1", source_id
            )
            await audit(conn, user, "source.delete", str(source_id))
            keys = asset_keys | ({row["blob_key"]} if row["blob_key"] else set())
            orphaned = await unreferenced_blobs(conn, keys)
        for key in orphaned:
            self.blobs.delete(key)
        return True


def _check_name(filename: str) -> tuple[str, str]:
    filename = Path(filename).name[:255] or "upload"
    kind = kind_for(filename)
    if kind is None:
        raise UnsupportedFile(f"Unsupported file type: {Path(filename).suffix or filename}")
    return filename, kind


async def audit(conn, user: User, action: str, target: str | None = None) -> None:
    await conn.execute(
        "insert into audit_log (tenant_id, user_id, action, target) values ($1, $2, $3, $4)",
        user.tenant_id,
        user.id,
        action,
        target,
    )
