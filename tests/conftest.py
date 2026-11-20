import json
import re
import uuid

import httpx
import pytest

from jarvis.accounts import create_user
from jarvis.adapters.embeddings import HashEmbedder
from jarvis.adapters.llm import BlockDone, CitationRef, Completed, TextDelta
from jarvis.api.app import create_app
from jarvis.config import Settings
from jarvis.container import Container
from jarvis.db import Database, migrate, resolve_database_urls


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


@pytest.fixture(scope="session")
async def container(tmp_path_factory):
    settings = Settings(_env_file=None, data_dir=tmp_path_factory.mktemp("jarvis"), embed_model="hash", rerank_model=None)
    admin_url, app_url = resolve_database_urls(settings)
    await migrate(admin_url, settings)
    db = Database(app_url)
    await db.connect()
    c = Container(settings, db, admin_url, HashEmbedder(settings.embed_dim), FakeLLM())
    yield c
    await c.close()


@pytest.fixture(scope="session")
async def client(container):
    app = create_app(container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
async def account(container):
    """A fresh tenant + user per test. Returns (user, auth headers)."""
    user, key = await create_user(container.admin_url, f"tenant-{uuid.uuid4().hex[:8]}", "owner@example.com")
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
