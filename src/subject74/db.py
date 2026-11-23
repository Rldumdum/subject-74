"""MongoDB access (Atlas): client, tenant-scoped collections, indexes and the Atlas Vector Search index.

Tenant isolation: tenant-owned collections are only reachable through `Database.tenant(id)`,
which returns a `TenantDB` whose collection wrappers add `tenant_id` to every filter, insert,
aggregation and `$vectorSearch` pre-filter. Application code never builds a tenant filter by
hand, so it can't forget one. `Database.system` exposes only the tables that aren't
tenant-owned (tenants, users, jobs).

Search uses two indexes on `chunks`:
- an Atlas Vector Search index (`chunk_vectors`) over `embedding` with `tenant_id`,
  `source_kind` and `source_id` as pre-filter fields, and
- a regular compound text index (`tenant_id` + `context`/`body`) for the keyword leg.
The free M0 tier allows only three Atlas Search/Vector Search indexes per cluster, so the
keyword leg deliberately uses the built-in text index instead of a second Atlas Search index.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import numpy as np
from bson.binary import Binary, BinaryVectorDtype
from pymongo import ASCENDING, DESCENDING, AsyncMongoClient, IndexModel, ReturnDocument
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.operations import SearchIndexModel


log = logging.getLogger(__name__)

VECTOR_INDEX = "chunk_vectors"
TENANT_COLLECTIONS = (
    "sources",
    "pages",
    "conversations",
    "messages",
    "chunks",
    "assets",
    "usage_events",
    "audit_log",
    "profiles",  # what Subject 74 has learned about each user (_id = user id)
    "artifacts",  # pages, documents, code and PDFs Subject 74 made in a chat
)


def now() -> datetime:
    return datetime.now(UTC)


def to_vector(vec: np.ndarray | Sequence[float]) -> Binary:
    """Packed float32 BSON vector: ~3x smaller than an array of doubles, and what Atlas indexes natively."""
    return Binary.from_vector(np.asarray(vec, dtype=np.float32).tolist(), BinaryVectorDtype.FLOAT32)


def out(doc: Mapping[str, Any] | None, *drop: str) -> dict[str, Any] | None:
    """API shape: `_id` -> `id`, internal fields removed."""
    if doc is None:
        return None
    d = {k: v for k, v in doc.items() if k not in ("tenant_id", "embedding", *drop)}
    if "_id" in d:
        d = {"id": d.pop("_id"), **d}
    return d


class EmbeddingMismatch(RuntimeError):
    pass


class Scoped:
    """One collection, seen by one tenant. Every operation is limited to that tenant's documents."""

    def __init__(self, coll: AsyncCollection, tenant_id: UUID):
        self.coll = coll
        self.tenant_id = tenant_id

    def _f(self, flt: Mapping[str, Any] | None = None) -> dict[str, Any]:
        f = dict(flt or {})
        if "tenant_id" in f and f["tenant_id"] != self.tenant_id:
            raise PermissionError("cross-tenant filter")
        f["tenant_id"] = self.tenant_id
        return f

    def _doc(self, doc: Mapping[str, Any]) -> dict[str, Any]:
        d = dict(doc)
        if d.get("tenant_id", self.tenant_id) != self.tenant_id:
            raise PermissionError("cross-tenant insert")
        d["tenant_id"] = self.tenant_id
        return d

    async def find_one(self, flt=None, *args, **kw):
        return await self.coll.find_one(self._f(flt), *args, **kw)

    def find(self, flt=None, *args, **kw):
        return self.coll.find(self._f(flt), *args, **kw)

    async def insert_one(self, doc):
        return await self.coll.insert_one(self._doc(doc))

    async def insert_many(self, docs, **kw):
        docs = [self._doc(d) for d in docs]
        if docs:
            await self.coll.insert_many(docs, **kw)

    async def update_one(self, flt, update, **kw):
        return await self.coll.update_one(self._f(flt), update, **kw)

    async def update_many(self, flt, update, **kw):
        return await self.coll.update_many(self._f(flt), update, **kw)

    async def find_one_and_update(self, flt, update, **kw):
        kw.setdefault("return_document", ReturnDocument.AFTER)
        return await self.coll.find_one_and_update(self._f(flt), update, **kw)

    async def find_one_and_delete(self, flt, **kw):
        return await self.coll.find_one_and_delete(self._f(flt), **kw)

    async def delete_many(self, flt):
        return await self.coll.delete_many(self._f(flt))

    async def count_documents(self, flt=None):
        return await self.coll.count_documents(self._f(flt))

    async def distinct(self, key, flt=None):
        return await self.coll.distinct(key, self._f(flt))

    async def aggregate(self, pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cursor = await self.coll.aggregate([{"$match": self._f()}, *pipeline])
        return await cursor.to_list()


class TenantDB:
    def __init__(self, db: Database, tenant_id: UUID):
        self.tenant_id = tenant_id
        self._db = db
        for name in TENANT_COLLECTIONS:
            setattr(self, name, Scoped(db.mdb[name], tenant_id))

    sources: Scoped
    pages: Scoped
    conversations: Scoped
    messages: Scoped
    chunks: Scoped
    assets: Scoped
    usage_events: Scoped
    audit_log: Scoped
    profiles: Scoped
    artifacts: Scoped

    async def vector_search(
        self,
        query_vector: np.ndarray,
        limit: int,
        *,
        kinds: list[str] | None = None,
        exclude_source_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        """Atlas Vector Search (ANN) over this tenant's chunks. The tenant is a pre-filter, not a post-filter."""
        flt: dict[str, Any] = {"tenant_id": self.tenant_id}
        if kinds:
            flt["source_kind"] = {"$in": kinds}
        if exclude_source_id:
            flt["source_id"] = {"$ne": exclude_source_id}
        pipeline = [
            {
                "$vectorSearch": {
                    "index": VECTOR_INDEX,
                    "path": "embedding",
                    "queryVector": [float(x) for x in query_vector],
                    "numCandidates": max(limit * 10, 100),
                    "limit": limit,
                    "filter": flt,
                }
            },
            {"$project": {"embedding": 0, "score": {"$meta": "vectorSearchScore"}}},
        ]
        cursor = await self._db.mdb.chunks.aggregate(pipeline)
        rows = await cursor.to_list()
        # Defence in depth: the pre-filter already did this.
        return [r for r in rows if r.get("tenant_id") == self.tenant_id]

    async def text_search(
        self,
        terms: list[str],
        limit: int,
        *,
        kinds: list[str] | None = None,
        exclude_source_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        """Keyword leg: OR of terms over context + body (compound text index, tenant prefix)."""
        if not terms:
            return []
        flt: dict[str, Any] = {"$text": {"$search": " ".join(terms)}}
        if kinds:
            flt["source_kind"] = {"$in": kinds}
        if exclude_source_id:
            flt["source_id"] = {"$ne": exclude_source_id}
        cursor = (
            self.chunks.find(flt, {"embedding": 0, "score": {"$meta": "textScore"}})
            .sort([("score", {"$meta": "textScore"})])
            .limit(limit)
        )
        return await cursor.to_list()


class Database:
    def __init__(self, uri: str, name: str, *, embed_dim: int, embed_signature: str):
        self.client: AsyncMongoClient = AsyncMongoClient(
            uri, tz_aware=True, uuidRepresentation="standard", appname="subject74", serverSelectionTimeoutMS=20_000
        )
        self.mdb = self.client[name]
        self.name = name
        self.embed_dim = embed_dim
        self.embed_signature = embed_signature

    # Collections that are not tenant-owned.
    @property
    def tenants(self) -> AsyncCollection:
        return self.mdb.tenants

    @property
    def users(self) -> AsyncCollection:
        return self.mdb.users

    @property
    def jobs(self) -> AsyncCollection:
        return self.mdb.jobs

    def tenant(self, tenant_id: UUID | str) -> TenantDB:
        return TenantDB(self, tenant_id if isinstance(tenant_id, UUID) else UUID(str(tenant_id)))

    async def connect(self, *, wait_for_index: bool = True, check_embedding: bool = True) -> None:
        await self.client.admin.command("ping")
        await self.ensure_indexes()
        if check_embedding:
            await self.check_embedding_model()
        await self.ensure_vector_index(wait=wait_for_index)

    async def close(self) -> None:
        await self.client.close()

    async def ping(self) -> None:
        await self.client.admin.command("ping")

    async def ensure_indexes(self) -> None:
        m = self.mdb
        await m.tenants.create_indexes([IndexModel("name", unique=True)])
        await m.users.create_indexes(
            [
                IndexModel("api_key_hash", unique=True),
                IndexModel([("tenant_id", ASCENDING), ("email", ASCENDING)], unique=True),
            ]
        )
        await m.sources.create_indexes(
            [
                IndexModel(
                    [("tenant_id", ASCENDING), ("sha256", ASCENDING)],
                    unique=True,
                    partialFilterExpression={"sha256": {"$type": "string"}},
                    name="tenant_sha",
                ),
                IndexModel([("tenant_id", ASCENDING), ("kind", ASCENDING), ("created_at", DESCENDING)]),
            ]
        )
        await m.pages.create_indexes([IndexModel([("tenant_id", 1), ("source_id", 1), ("page_index", 1)])])
        await m.conversations.create_indexes([IndexModel([("tenant_id", 1), ("user_id", 1), ("updated_at", -1)])])
        await m.messages.create_indexes([IndexModel([("tenant_id", 1), ("conversation_id", 1), ("created_at", 1)])])
        await m.chunks.create_indexes(
            [
                IndexModel([("tenant_id", 1), ("source_id", 1), ("ord", 1)]),
                IndexModel([("tenant_id", 1), ("source_kind", 1)]),
                IndexModel([("tenant_id", 1), ("meta.user_message_id", 1)], sparse=True),
                IndexModel(
                    [("tenant_id", ASCENDING), ("context", "text"), ("body", "text")],
                    default_language="none",  # no stemming/stop words: matches codes, names, numbers
                    name="chunk_text",
                ),
            ]
        )
        await m.assets.create_indexes(
            [IndexModel([("tenant_id", 1), ("source_id", 1), ("page_index", 1)]), IndexModel([("tenant_id", 1), ("blob_key", 1)])]
        )
        await m.jobs.create_indexes([IndexModel([("status", 1), ("run_after", 1)])])
        await m.usage_events.create_indexes([IndexModel([("tenant_id", 1), ("created_at", -1)])])
        await m.audit_log.create_indexes([IndexModel([("tenant_id", 1), ("created_at", -1)])])
        await m.artifacts.create_indexes([IndexModel([("tenant_id", 1), ("conversation_id", 1), ("created_at", 1)])])

    def vector_index_definition(self) -> dict[str, Any]:
        return {
            "fields": [
                {"type": "vector", "path": "embedding", "numDimensions": self.embed_dim, "similarity": "cosine"},
                {"type": "filter", "path": "tenant_id"},
                {"type": "filter", "path": "source_kind"},
                {"type": "filter", "path": "source_id"},
            ]
        }

    async def check_embedding_model(self) -> None:
        """Vectors from different models (or prefix schemes) are not comparable: refuse to mix them."""
        info = await self.mdb.settings.find_one({"_id": "embedding"})
        if info is None:
            await self.mdb.settings.update_one(
                {"_id": "embedding"},
                {"$setOnInsert": {"signature": self.embed_signature, "dim": self.embed_dim, "at": now()}},
                upsert=True,
            )
            return
        if info["signature"] != self.embed_signature or info["dim"] != self.embed_dim:
            if await self.mdb.chunks.estimated_document_count() == 0:
                await self.set_embedding_model()
                return
            raise EmbeddingMismatch(
                f"The database holds embeddings from {info['signature']} ({info['dim']}-d) but Subject 74 is configured "
                f"for {self.embed_signature} ({self.embed_dim}-d). Run `subject74 reembed` to re-embed every chunk "
                "with the configured model, or change SUBJECT74_EMBED_MODEL/SUBJECT74_EMBED_DIM back."
            )

    async def set_embedding_model(self) -> None:
        await self.mdb.settings.update_one(
            {"_id": "embedding"},
            {"$set": {"signature": self.embed_signature, "dim": self.embed_dim, "at": now()}},
            upsert=True,
        )

    async def _vector_index(self) -> dict[str, Any] | None:
        cursor = await self.mdb.chunks.list_search_indexes(VECTOR_INDEX)
        found = await cursor.to_list()
        return found[0] if found else None

    async def ensure_vector_index(self, wait: bool = True, timeout: float = 300) -> None:
        if "chunks" not in await self.mdb.list_collection_names():
            await self.mdb.create_collection("chunks")
        idx = await self._vector_index()
        definition = self.vector_index_definition()
        if idx is None:
            log.info("creating Atlas Vector Search index %s (%d-d, cosine)", VECTOR_INDEX, self.embed_dim)
            await self.mdb.chunks.create_search_index(
                SearchIndexModel(definition=definition, name=VECTOR_INDEX, type="vectorSearch")
            )
        else:
            current = idx.get("latestDefinition") or {}
            dims = [f.get("numDimensions") for f in current.get("fields", []) if f.get("type") == "vector"]
            if dims != [self.embed_dim] or len(current.get("fields", [])) != len(definition["fields"]):
                log.info("updating Atlas Vector Search index %s to %d-d", VECTOR_INDEX, self.embed_dim)
                await self.mdb.chunks.update_search_index(VECTOR_INDEX, definition)
        if wait:
            await self.wait_for_vector_index(timeout)

    async def wait_for_vector_index(self, timeout: float = 300) -> None:
        deadline = time.monotonic() + timeout
        logged = False
        while True:
            idx = await self._vector_index()
            if idx and idx.get("queryable") and idx.get("status") == "READY":
                return
            if time.monotonic() > deadline:
                raise TimeoutError(f"Atlas Vector Search index {VECTOR_INDEX} not ready: {idx and idx.get('status')}")
            if not logged:
                log.info("waiting for Atlas Vector Search index %s (status %s)…", VECTOR_INDEX, idx and idx.get("status"))
                logged = True
            await asyncio.sleep(3)
