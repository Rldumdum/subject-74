"""One-off import of a Jarvis (Postgres + pgvector) database into Subject 74's MongoDB.

Copies tenants, users (existing jv_ API keys keep working), sources, pages, conversations,
messages, chunks (with their embeddings, converted to packed float32 vectors), captured images,
usage and audit records. Original files stay where they are (data/blobs) and keep their keys.
Idempotent: documents are upserted by id, so it can be re-run.

    uv run --with pgserver --with asyncpg python scripts/import_from_postgres.py [--pg data/pg] [--url postgresql://...]

Re-embedding isn't needed when the Postgres chunks were embedded with the model Subject 74 is
configured for (default BAAI/bge-small-en-v1.5); otherwise run `subject74 reembed` afterwards.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path

import asyncpg
from pymongo import ReplaceOne

from subject74.config import get_settings
from subject74.db import Database, to_vector

BATCH = 500
NS = uuid.UUID("5d2b8e0e-6c38-4c8e-9f3c-9b0d8f1e7a21")


def _json(v):
    return json.loads(v) if isinstance(v, str) else v


def _pg_url(pgdir: Path) -> str:
    import pgserver

    for attempt in range(24):  # slow crash recovery after an unclean shutdown
        try:
            srv = pgserver.get_server(pgdir, cleanup_mode="stop")
            return srv.get_uri()
        except Exception as e:  # noqa: BLE001
            print(f"waiting for embedded Postgres ({type(e).__name__})…")
            time.sleep(5)
    raise SystemExit(f"Embedded Postgres in {pgdir} did not start")


async def _connect(url: str) -> asyncpg.Connection:
    for _ in range(60):
        try:
            return await asyncpg.connect(url)
        except asyncpg.exceptions.CannotConnectNowError:
            await asyncio.sleep(5)
    raise SystemExit("Postgres never accepted connections")


async def _copy(pg, coll, sql: str, convert, label: str) -> int:
    n, ops = 0, []
    async with pg.transaction():
        async for row in pg.cursor(sql, prefetch=BATCH):
            doc = convert(dict(row))
            ops.append(ReplaceOne({"_id": doc["_id"]}, doc, upsert=True))
            if len(ops) >= BATCH:
                await coll.bulk_write(ops, ordered=False)
                n += len(ops)
                ops = []
                print(f"  {label}: {n}", end="\r")
    if ops:
        await coll.bulk_write(ops, ordered=False)
        n += len(ops)
    print(f"  {label}: {n}      ")
    return n


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pg", type=Path, default=Path("data/pg"), help="embedded pgserver directory")
    ap.add_argument("--url", help="Postgres URL instead of the embedded server")
    args = ap.parse_args()

    settings = get_settings()
    url = args.url or await asyncio.to_thread(_pg_url, args.pg.resolve())
    pg = await _connect(url)
    model = await pg.fetchval("select embed_model from chunks limit 1")
    if model and model != settings.embed_model:
        print(f"note: Postgres chunks were embedded with {model}; Subject 74 uses {settings.embed_model}. Run `subject74 reembed` after.")

    from subject74.adapters.embeddings import prefixes_for

    signature = f"{model or settings.embed_model}|passage:{prefixes_for(model or settings.embed_model)[1]!r}"
    db = Database(settings.mongodb_uri, settings.mongodb_db, embed_dim=settings.embed_dim, embed_signature=signature)
    await db.connect(wait_for_index=False)
    m = db.mdb
    print(f"importing into MongoDB database {db.name!r}")

    def rid(d, key="id"):
        d["_id"] = d.pop(key)
        return d

    await _copy(pg, m.tenants, "select id, name, created_at from tenants", rid, "tenants")
    await _copy(pg, m.users, "select id, tenant_id, email, role, api_key_hash, created_at from users", rid, "users")

    def source(d):
        d["meta"] = _json(d["meta"]) or {}
        d["meta"].pop("progress", None)
        return rid(d)

    await _copy(
        pg,
        m.sources,
        "select id, tenant_id, owner_id, kind, title, filename, sha256, blob_key, status, error, meta, created_at,"
        " updated_at from sources",
        source,
        "sources",
    )

    def page(d):
        d["_id"] = uuid.uuid5(NS, f"page:{d['source_id']}:{d['page_index']}")
        return d

    await _copy(
        pg, m.pages, "select tenant_id, source_id, page_index, page_label, char_count, needs_ocr, ocr from pages", page, "pages"
    )
    await _copy(
        pg,
        m.conversations,
        "select id, tenant_id, user_id, title, memory_source_id, created_at, updated_at from conversations",
        rid,
        "conversations",
    )

    def message(d):
        d["citations"] = _json(d["citations"]) or []
        d["usage"] = _json(d["usage"])
        return rid(d)

    await _copy(
        pg,
        m.messages,
        "select id, tenant_id, conversation_id, role, content, citations, usage, created_at from messages",
        message,
        "messages",
    )

    def chunk(d):
        d["embedding"] = to_vector(json.loads(d.pop("embedding_text")))
        d["blocks"] = _json(d["blocks"])
        d["meta"] = _json(d["meta"]) or {}
        d["gen"] = "memory" if d["source_kind"] == "conversation" else "import"
        return rid(d)

    await _copy(
        pg,
        m.chunks,
        "select id, tenant_id, source_id, source_kind, ord, context, body, blocks, embedding::text as embedding_text,"
        " embed_model, meta, created_at from chunks",
        chunk,
        "chunks",
    )

    def asset(d):
        d["bbox"] = _json(d["bbox"])
        return rid(d)

    await _copy(
        pg,
        m.assets,
        "select id, tenant_id, source_id, page_index, kind, blob_key, width, height, bbox, ocr_text, ocr_confidence,"
        " created_at, (row_number() over (partition by source_id order by page_index nulls last, created_at)) - 1 as ord"
        " from assets",
        asset,
        "assets",
    )

    def numbered(table):
        def conv(d):
            d["_id"] = uuid.uuid5(NS, f"{table}:{d.pop('id')}")
            return d

        return conv

    await _copy(
        pg,
        m.usage_events,
        "select id, tenant_id, user_id, kind, model, input_tokens, output_tokens, cache_read_tokens, created_at"
        " from usage_events",
        numbered("usage"),
        "usage_events",
    )
    await _copy(
        pg, m.audit_log, "select id, tenant_id, user_id, action, target, created_at from audit_log", numbered("audit"), "audit_log"
    )
    await pg.close()
    print("waiting for Atlas Vector Search to index the imported chunks…")
    await db.wait_for_vector_index()
    await db.close()
    print("done")


if __name__ == "__main__":
    asyncio.run(main())
