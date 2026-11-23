"""Subject 74 answers from her own knowledge unless she needs the user's material, remembers who the
user is, and records every turn (even an interrupted one)."""

import asyncio

from conftest import chat, drain

from subject74.profile import parse_profile, render


async def test_small_talk_and_general_questions_skip_the_knowledge_base(client, container, account):
    _, h = account
    done, text, events = await chat(client, h, "Hello")
    names = [e for e, _ in events]
    assert "sources" not in names
    assert ("status", {"stage": "searching"}) not in events
    assert ("status", {"stage": "thinking"}) in events
    assert container.llm.calls[-1]["searched"] is False
    assert text.startswith("Hi") and done["citations"] == []


async def test_questions_about_their_material_search_and_cite(client, container, account):
    _, h = account
    await client.post("/api/notes", json={"title": "Exam", "text": "The anatomy midterm covers the skeletal system."}, headers=h)
    await drain(container)
    done, _, events = await chat(client, h, "What does my anatomy midterm cover?")
    names = [e for e, _ in events]
    assert names.index("status") < names.index("sources") < names.index("done")
    assert container.llm.calls[-1]["searched"] is True
    assert done["citations"] and "skeletal" in done["citations"][0]["cited_text"]


async def test_subject74_learns_the_profile_and_uses_it(client, container, account):
    user, h = account
    await chat(client, h, "Hi, my name is Rhea. Remember that my nursing board exam is in March.")

    # A profile update is queued for after the conversation goes quiet (debounced, one per user).
    await chat(client, h, "Remember that I prefer short answers.")
    tdb = container.db.tenant(user.tenant_id)
    queued = await container.db.jobs.count_documents(
        {"tenant_id": user.tenant_id, "kind": "update_profile", "status": "queued"}
    )
    assert queued == 1

    assert await container.profiles.update(tdb, user.id)
    r = await client.get("/api/profile", headers=h)
    profile = r.json()
    assert profile["name"] == "Rhea"
    assert "My nursing board exam is in March." in profile["facts"]
    assert "I prefer short answers." in profile["facts"]

    # Every later turn knows it, without a search.
    await chat(client, h, "Hello")
    system = container.llm.calls[-1]["system"]
    assert "Their name is Rhea." in system and "nursing board exam" in system

    # The user can correct it; later updates build on the edit.
    r = await client.put("/api/profile", json={"name": "Rhea", "facts": ["Studies nursing."]}, headers=h)
    assert r.json()["facts"] == ["Studies nursing."]
    await chat(client, h, "Remember that my sister is called Ana.")
    assert await container.profiles.update(tdb, user.id)
    facts = (await client.get("/api/profile", headers=h)).json()["facts"]
    assert facts == ["Studies nursing.", "My sister is called Ana."]


async def test_an_interrupted_answer_is_still_recorded_and_remembered(client, container, account):
    user, _ = account
    llm = container.llm
    llm.hold = asyncio.Event()
    stream = container.chat.stream(user, "What is the code for the gym locker room?", voice=True)
    try:
        events = []
        async for ev in stream:
            events.append(ev)
            if ev["event"] == "delta":
                break  # the user spoke over the answer: the client goes away mid-reply
        await stream.aclose()
    finally:
        llm.hold = None
    conv_id = events[0]["data"]["conversation_id"]
    for _ in range(50):
        if not container.chat._background:
            break
        await asyncio.sleep(0.05)

    tdb = container.db.tenant(user.tenant_id)
    msgs = await tdb.messages.find({"conversation_id": __import__("uuid").UUID(conv_id)}).sort("created_at", 1).to_list()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["voice"] is True
    assert msgs[1]["interrupted"] is True and msgs[1]["content"].startswith("I couldn't find")

    await drain(container)  # index_turn: the exchange is in memory
    chunk = await tdb.chunks.find_one({"meta.conversation_id": conv_id})
    assert chunk is not None and "gym locker room" in chunk["body"]


def test_profile_parsing_and_rendering():
    assert parse_profile('Sure! {"name": " Rhea ", "facts": ["Studies nursing.", "studies nursing.", ""]}') == {
        "name": "Rhea",
        "facts": ["Studies nursing."],
    }
    assert parse_profile('{"name": "Rhea", "facts": ["Name is Rhea.", "Her name is Rhea", "Board exam in March."]}') == {
        "name": "Rhea",
        "facts": ["Board exam in March."],
    }
    assert parse_profile("no json here") is None
    assert parse_profile('{"name": null}') is None
    assert "don't know much" in render(None)
    text = render({"name": "Rhea", "facts": ["Lives in Davao."]})
    assert "What you know about Rhea" in text and "- Lives in Davao." in text
