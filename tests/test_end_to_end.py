import uuid
from uuid import UUID

import pytest

from fpdf import FPDF

from conftest import chat, drain, new_user


def make_pdf() -> bytes:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    for text in [
        "Introduction. This manual covers maintenance of the hydraulic press.",
        "Section 4. The torque specification for the M8 flange bolt is 25 Nm. Inspect the seals monthly.",
        "Appendix. Contact the service desk for replacement parts.",
    ]:
        pdf.add_page()
        pdf.multi_cell(0, 10, text)
    return bytes(pdf.output())


async def upload(client, headers, name, data):
    r = await client.post("/api/sources", files={"file": (name, data)}, headers=headers)
    assert r.status_code == 202, r.text
    return r.json()


async def test_requires_api_key(client):
    assert (await client.get("/api/sources")).status_code == 401
    assert (await client.get("/api/sources", headers={"Authorization": "Bearer jv_nope"})).status_code == 401


async def test_pdf_answer_cites_the_right_page(client, container, account):
    _, h = account
    src = await upload(client, h, "press-manual.pdf", make_pdf())
    assert src["status"] == "queued"
    await drain(container)

    src = (await client.get(f"/api/sources/{src['id']}", headers=h)).json()
    assert src["status"] == "ready", src
    assert src["meta"]["pages"] == 3

    done, text, events = await chat(client, h, "What is the torque specification for the M8 flange bolt?")
    cite = done["citations"][0]
    assert cite["source_kind"] == "pdf"
    assert cite["pages"] == ["2"]
    assert "25 Nm" in cite["cited_text"]
    assert text.endswith("[1]")
    # stream order: meta -> thinking -> searching (Subject 74 chose to look it up) -> sources -> answering -> deltas
    assert events[:5] == [
        events[0],
        ("status", {"stage": "thinking"}),
        ("status", {"stage": "searching"}),
        events[3],
        ("status", {"stage": "answering"}),
    ]
    assert events[0][0] == "meta" and events[3][0] == "sources"
    assert next(d for e, d in events if e == "sources")["sources"][0]["title"] == "press-manual"

    # signed link serves the original PDF; tampering or a header-less request is refused
    link = (await client.get(f"/api/sources/{src['id']}/link", headers=h)).json()["url"]
    r = await client.get(link)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
    assert (await client.get(link.replace("sig=", "sig=0"))).status_code == 403


async def test_rename_and_stats(client, container, account):
    _, h = account
    done, _, _ = await chat(client, h, "hello there")
    cid = done["conversation_id"]
    assert (await client.patch(f"/api/conversations/{cid}", json={"title": "Greetings"}, headers=h)).status_code == 200
    convs = (await client.get("/api/conversations", headers=h)).json()
    assert convs[0]["title"] == "Greetings"
    await drain(container)
    stats = (await client.get("/api/stats", headers=h)).json()
    assert stats["memories"] == 1 and stats["documents"] == 0


async def test_conversations_become_searchable_memory(client, container, account):
    _, h = account
    first, _, _ = await chat(client, h, "Remember that my locker code is 4417 at the Davao office.")
    await drain(container)  # indexes the turn into memory

    # A brand-new conversation can recall it, with a citation back to the old conversation.
    done, _, _ = await chat(client, h, "What is my locker code at the office?")
    cite = done["citations"][0]
    assert cite["source_kind"] == "conversation"
    assert cite["conversation_id"] == first["conversation_id"]
    assert "4417" in cite["cited_text"]

    # Inside the original conversation, its own memory is not re-retrieved (it's already in history).
    await chat(client, h, "Thanks. Anything else on file?", first["conversation_id"])
    last_call = container.llm.calls[-1]
    assert not any(first["conversation_id"] in s.title for s in last_call["sources"])
    assert any("4417" in m["content"] for m in last_call["history"])


async def test_tenants_cannot_see_each_other(client, container, account):
    user_a, h_a = account
    r = await client.post("/api/notes", json={"title": "Falcon", "text": "Project Falcon budget is 1.2 million euros."}, headers=h_a)
    note_id = r.json()["id"]
    await drain(container)

    user_b, key_b = await new_user(container, f"other-{uuid.uuid4().hex[:8]}", "b@example.com")
    h_b = {"Authorization": f"Bearer {key_b}"}
    assert (await client.post("/api/search", json={"query": "Project Falcon budget"}, headers=h_b)).json() == []
    assert (await client.get(f"/api/sources/{note_id}", headers=h_b)).status_code == 404
    assert (await client.post("/api/search", json={"query": "Project Falcon budget"}, headers=h_a)).json()

    # Data-layer guarantee: tenant scoping is structural, not a filter each query must remember.
    tdb_a, tdb_b = container.db.tenant(user_a.tenant_id), container.db.tenant(user_b.tenant_id)
    assert await tdb_b.chunks.count_documents({"source_id": UUID(note_id)}) == 0
    assert await tdb_a.chunks.count_documents({"source_id": UUID(note_id)}) == 1
    qvec = await container.embedder.embed_query("Project Falcon budget")
    assert await tdb_b.vector_search(qvec, 50) == []  # tenant is a $vectorSearch pre-filter
    assert len(await tdb_a.vector_search(qvec, 50)) == 1
    with pytest.raises(PermissionError):  # a scoped collection refuses another tenant's id
        await tdb_b.chunks.count_documents({"tenant_id": user_a.tenant_id})


async def test_dedupe_unsupported_and_delete(client, container, account):
    _, h = account
    a = await upload(client, h, "notes.md", b"# Wifi\n\nThe guest wifi password is mango-42.")
    b = await upload(client, h, "copy.md", b"# Wifi\n\nThe guest wifi password is mango-42.")
    assert b["duplicate"] and b["id"] == a["id"]
    r = await client.post("/api/sources", files={"file": ("x.exe", b"MZ")}, headers=h)
    assert r.status_code == 415

    await drain(container)
    assert (await client.post("/api/search", json={"query": "guest wifi password"}, headers=h)).json()
    assert (await client.delete(f"/api/sources/{a['id']}", headers=h)).status_code == 204
    assert (await client.post("/api/search", json={"query": "guest wifi password"}, headers=h)).json() == []


class StrictReranker:
    """Like a cross-encoder on compound questions: high only if the passage covers the whole query."""

    async def rerank(self, query, docs):
        import re

        from subject74.retrieval import _STOPWORDS

        words = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 3 and w not in _STOPWORDS}
        return [10.0 if words <= set(re.findall(r"\w+", d.lower())) else -10.0 for d in docs]


async def test_compound_question_retrieves_a_source_for_each_part(client, container, account):
    _, h = account
    await client.post("/api/notes", json={"title": "Car", "text": "My car plate number is LAB 1234."}, headers=h)
    await client.post("/api/notes", json={"title": "Bolt", "text": "The flange bolt torque is 25 Nm."}, headers=h)
    await drain(container)

    retriever = container.retriever
    saved = retriever.reranker, retriever.rerank_min_score
    retriever.reranker, retriever.rerank_min_score = StrictReranker(), -6.0
    try:
        r = await client.post(
            "/api/search", json={"query": "What is the flange bolt torque, and what is my car plate number?"}, headers=h
        )
    finally:
        retriever.reranker, retriever.rerank_min_score = saved
    assert {hit["title"] for hit in r.json()} == {"Car", "Bolt"}


async def test_unanswerable_question_gets_no_citations(client, account):
    _, h = account
    done, text, events = await chat(client, h, "What is the warranty period of the hydraulic press?")
    assert ("status", {"stage": "searching"}) in events
    assert done["citations"] == []
    assert "couldn't find" in text
