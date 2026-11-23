import asyncio
import json
import os
import re
import time
import uuid

import httpx
import pytest

from subject74.accounts import create_user
from subject74.adapters.embeddings import HashEmbedder
from subject74.adapters.llm import (
    BlockDone,
    CitationRef,
    Completed,
    SearchFinished,
    SearchStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
    run_tool,
)
from subject74.api.app import create_app
from subject74.config import Settings
from subject74.container import Container
from subject74.db import VECTOR_INDEX, Database


class FakeLLM:
    """Small talk is answered directly; anything else searches the knowledge base and cites the
    paragraph sharing the most words with the question. complete() plays the profile updater."""

    model = "fake-llm"
    SMALL_TALK = {"hi", "hello", "hey", "thanks", "thank you", "how are you"}

    def __init__(self):
        self.calls: list[dict] = []
        self.hold: asyncio.Event | None = None  # set by a test to pause mid-answer

    async def stream_answer(self, *, system, history, question, search=None, tools=None):
        message = question.split("\n\n", 1)[-1]
        tools = {t.name: t for t in tools or []}
        call = {"system": system, "history": history, "question": question, "sources": [], "searched": False, "tools": list(tools)}
        self.calls.append(call)
        # Action tools: "call me X", "make me a PDF about Y", "make me a page about Y".
        use = None
        if m := re.search(r"call me (\w+)", message, re.I):
            use = ("update_user_profile", {"name": m.group(1), "remember": ["Likes nicknames."]})
        elif m := re.search(r"make me a pdf about (.+?)[.!]?$", message, re.I):
            use = ("create_pdf", {"title": m.group(1).title(), "markdown": f"# {m.group(1).title()}\n\n- point one\n- point two"})
        elif m := re.search(r"make me a page about (.+?)[.!]?$", message, re.I):
            use = ("create_artifact", {"title": m.group(1).title(), "kind": "html", "content": f"<h1>{m.group(1)}</h1>"})
        if use and use[0] in tools:
            yield TextDelta("On it.")
            yield ToolStarted(use[0], tools[use[0]].label)
            text, error = await run_tool(tools[use[0]], use[1])
            call["tool_result"] = text
            yield ToolFinished(use[0], error)
            yield TextDelta("Done!")
            yield BlockDone([])
            yield Completed("end_turn", self.model, 60, 12, 0)
            return
        if search is None or message.strip().lower().strip("!.? ") in self.SMALL_TALK:
            yield TextDelta("Hi! How can I help?")
            yield BlockDone([])
            yield Completed("end_turn", self.model, 50, 10, 0)
            return
        yield SearchStarted()
        sources = await search(message)
        call["sources"], call["searched"] = sources, True
        yield SearchFinished()
        words = {w for w in re.findall(r"\w+", message.lower()) if len(w) > 3}
        best, best_score = None, 0
        for s in sources:
            for bi, b in enumerate(s.blocks):
                score = len(words & set(re.findall(r"\w+", b.lower())))
                if score > best_score:
                    best, best_score = (s, bi), score
        yield TextDelta("I couldn't find that in your knowledge base." if best is None else "Here is what I found.")
        if self.hold is not None:
            await self.hold.wait()
        if best is None:
            yield BlockDone([])
        else:
            s, bi = best
            yield BlockDone([CitationRef(s.index, bi, bi + 1, s.blocks[bi])])
        yield Completed("end_turn", self.model, 100, 20, 0)

    async def complete(self, *, system, prompt, max_tokens=2000):
        """Profile updater: keeps the current facts, adds "my name is X" and "remember that ..."."""
        current = json.loads(prompt.split("<current_profile>\n", 1)[1].split("\n</current_profile>", 1)[0])
        new = prompt.split("<new_messages>\n", 1)[1]
        name, facts = current.get("name"), list(current.get("facts") or [])
        for line in new.splitlines():
            if not line.startswith("User: "):
                continue
            if m := re.search(r"my name is (\w+)", line, re.I):
                name = m.group(1)
            if m := re.search(r"remember that (.+?)[.!]?$", line, re.I):
                facts.append(m.group(1)[0].upper() + m.group(1)[1:] + ".")
        return "Here you go:\n" + json.dumps({"name": name, "facts": facts})


TEST_DB = "subject74_test"
_created_tenants: list = []


@pytest.fixture(scope="session")
async def container(tmp_path_factory):
    """Real MongoDB (Atlas, for $vectorSearch) in a separate `subject74_test` database.

    URI: SUBJECT74_TEST_MONGODB_URI, else SUBJECT74_MONGODB_URI from .env. Every test works in its own
    fresh tenant; at the end of the session the tenants this run created are removed.
    """
    uri = os.environ.get("SUBJECT74_TEST_MONGODB_URI") or Settings().mongodb_uri
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path_factory.mktemp("subject74"),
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
    from subject74.db import TENANT_COLLECTIONS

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
