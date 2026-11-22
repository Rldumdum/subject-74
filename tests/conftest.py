import asyncio
import json
import os
import re
import time
import uuid

import httpx
import pytest

from yanna.accounts import create_user
from yanna.adapters.embeddings import HashEmbedder
from yanna.adapters.llm import BlockDone, CitationRef, Completed, TextDelta
from yanna.api.app import create_app
from yanna.config import Settings
from yanna.container import Container
from yanna.db import VECTOR_INDEX, Database


class FakeLLM:
    """Cites the search-result paragraph sharing the most words with the question."""

    model = "fake-llm"

    def __init__(self):
        self.calls: list[dict] = []

    async def stream_answer(self, *, system, history, sources, question):
        self.calls.append({"system": system, "history": history, "sources": sources, "question": question})
        words = {w for w in re.findall(r"\w+", question.lower()) if len(w) > 3}
        best, best_score = None, 0
        for si, s in enumerate(sources):
            for bi, b in enumerate(s.blocks):
                score = len(words & set(re.findall(r"\w+", b.lower())))
                if score > best_score:
                    best, best_score = (si, bi), score
        if best is None:
            yield TextDelta("I couldn't find that in your knowledge base.")
            yield BlockDone([])
        else:
            si, bi = best
            yield TextDelta("Here is what I found.")
            yield BlockDone([CitationRef(si, bi, bi + 1, sources[si].blocks[bi])])
        yield Completed("end_turn", self.model, 100, 20, 0)


TEST_DB = "yanna_test"
_created_tenants: list = []


@pytest.fixture(scope="session")
async def container(tmp_path_factory):
    """Real MongoDB (Atlas, for $vectorSearch) in a separate `yanna_test` database.

    URI: YANNA_TEST_MONGODB_URI, else YANNA_MONGODB_URI from .env. Every test works in its own
    fresh tenant; at the end of the session the tenants this run created are removed.
    """
    uri = os.environ.get("YANNA_TEST_MONGODB_URI") or Settings().mongodb_uri
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path_factory.mktemp("yanna"),
        embed_model="hash",
        rerank_model=None,
        mongodb_uri=uri,
        mongodb_db=TEST_DB,
    )
    db = Database(uri, TEST_DB, embed_dim=settings.embed_dim, embed_signature="hash")
    await db.connect()
    c = Container(settings, db, HashEmbedder(settings.embed_dim), FakeLLM())
    yield c
    await _remove_test_tenants(db)
    await c.close()


async def _remove_test_tenants(db: Database) -> None:
    from yanna.db import TENANT_COLLECTIONS

    ids = list(_created_tenants)
    if not ids:
        return
    for name in (*TENANT_COLLECTIONS, "jobs", "users"):
        await db.mdb[name].delete_many({"tenant_id": {"$in": ids}})
    await db.tenants.delete_many({"_id": {"$in": ids}})


async def new_user(container, tenant: str, email: str):
    user, key = await create_user(container.db, tenant, email)
    _created_tenants.append(user.tenant_id)
    return user, key


async def drain(container, timeout: float = 60) -> int:
    """Run queued jobs, then wait until Atlas Vector Search has indexed every chunk.

    Atlas Search indexes are eventually consistent (typically ~1 s behind writes)."""
    n = await container.worker.drain()
    coll = container.db.mdb.chunks
    probe = [1.0] + [0.0] * (container.settings.embed_dim - 1)
    deadline = time.monotonic() + timeout
    while True:
        total = await coll.count_documents({})
        if total == 0:
            return n
        cursor = await coll.aggregate(
            [
                {"$vectorSearch": {"index": VECTOR_INDEX, "path": "embedding", "queryVector": probe, "exact": True, "limit": total}},
                {"$count": "n"},
            ]
        )
        seen = ((await cursor.to_list()) or [{"n": 0}])[0]["n"]
        if seen >= total or time.monotonic() > deadline:
            return n
        await asyncio.sleep(0.5)


@pytest.fixture(scope="session")
async def client(container):
    app = create_app(container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
async def account(container):
    """A fresh tenant + user per test. Returns (user, auth headers)."""
    user, key = await new_user(container, f"test-{uuid.uuid4().hex[:8]}", "owner@example.com")
    return user, {"Authorization": f"Bearer {key}"}


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events, event, data = [], None, []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
        elif not line.strip() and event:
            events.append((event, json.loads("\n".join(data))))
            event, data = None, []
    return events


async def chat(client, headers, message, conversation_id=None):
    body = {"message": message}
    if conversation_id:
        body["conversation_id"] = conversation_id
    r = await client.post("/api/chat", json=body, headers=headers)
    assert r.status_code == 200, r.text
    events = parse_sse(r.text)
    done = next(d for e, d in events if e == "done")
    text = "".join(d["text"] for e, d in events if e == "delta")
    return done, text, events
