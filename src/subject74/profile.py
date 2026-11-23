"""What Subject 74 knows about the user: a short, durable profile learned from their conversations.

After a conversation goes quiet, a background job reads the new messages and asks the (fast)
model to update the profile: name, studies/work, goals, people, preferences, and anything the
user asked Subject 74 to remember or forget. Every chat turn gets the profile in its system prompt,
so Subject 74 knows the user without searching. The user can read and edit it (GET/PUT /api/profile).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from subject74.adapters.llm import ChatLLM
from subject74.db import Database, TenantDB, now

log = logging.getLogger(__name__)

MAX_FACTS = 40
MAX_FACT_CHARS = 300

UPDATER_SYSTEM = """You maintain the long-term memory that Subject 74, a personal AI assistant, keeps \
about one user. You get the current profile and new conversation messages, and return the updated \
profile.

Keep durable, useful facts about the user: their name and how they like to be called, where they \
live, what they study or do for work, courses, projects and goals, important people (with names), \
dates and deadlines, preferences (language, tone, interests, likes/dislikes), and anything they \
explicitly asked Subject 74 to remember. Remove a fact when the user asks Subject 74 to forget it or when \
newer messages contradict it, and update facts that changed.

Do NOT keep: what the user merely asked about (general questions, topics they looked up), Subject 74's \
own answers, one-off small talk, or guesses. Only record what the user said or clearly implied \
about themselves. Write each fact as one short English sentence with no subject and no pronoun \
("Studies nursing at UP Open University.", "Board exam is in March."): never "he", "she" or "her", \
and never guess gender from a name; use pronouns only if the user stated theirs, as a fact of its \
own. The name goes in "name", not in a fact. No duplicates or near-duplicates: merge related facts \
into one. At most 40 facts.

Reply with JSON only, no prose: {"name": "<what to call the user, or null>", "facts": ["...", "..."]}"""


def render(profile: dict[str, Any] | None) -> str:
    """The profile as a system-prompt section."""
    facts = (profile or {}).get("facts") or []
    name = (profile or {}).get("name")
    if not facts and not name:
        return (
            "\n\nYou don't know much about the user yet. Get to know them naturally over time "
            "(their name, what they study or do, what they're working towards)."
        )
    who = name or "the user"
    lines = [f"- Their name is {name}."] if name else []
    lines += [f"- {f}" for f in facts]
    return (
        f"\n\nWhat you know about {who} from past conversations (use it naturally; don't recite it):\n"
        + "\n".join(lines)
    )


def _clean_facts(facts: Any) -> list[str]:
    out: list[str] = []
    for f in facts if isinstance(facts, list) else []:
        f = " ".join(str(f).split())[:MAX_FACT_CHARS]
        if f and f.lower() not in {x.lower() for x in out}:
            out.append(f)
    return out[:MAX_FACTS]


def parse_profile(text: str) -> dict[str, Any] | None:
    """The model's JSON reply -> {"name", "facts"}; None if it isn't usable."""
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("facts"), list):
        return None
    name = data.get("name")
    name = " ".join(str(name).split())[:80] if isinstance(name, str) and name.strip() else None
    facts = _clean_facts(data["facts"])
    if name:  # the name lives in "name"; drop "Name is X." style restatements
        facts = [f for f in facts if not re.fullmatch(rf"(?:\w+\s+)?name is {re.escape(name)}\.?", f, re.IGNORECASE)]
    return {"name": name, "facts": facts}


class ProfileService:
    def __init__(self, db: Database, llm: ChatLLM):
        self.db = db
        self.llm = llm

    async def get(self, tdb: TenantDB, user_id: UUID) -> dict[str, Any]:
        doc = await tdb.profiles.find_one({"_id": user_id}) or {}
        return {"name": doc.get("name"), "facts": doc.get("facts") or [], "updated_at": doc.get("updated_at")}

    async def set(self, tdb: TenantDB, user_id: UUID, name: str | None, facts: list[str]) -> dict[str, Any]:
        """Manual edit from the UI. The background updater builds on it, so edits stick."""
        name = " ".join(name.split())[:80] if name and name.strip() else None
        await tdb.profiles.update_one(
            {"_id": user_id},
            {"$set": {"name": name, "facts": _clean_facts(facts), "updated_at": now(), "edited_at": now()}},
            upsert=True,
        )
        return await self.get(tdb, user_id)

    async def update_job(self, job: dict[str, Any]) -> None:
        tdb = self.db.tenant(job["tenant_id"])
        user_id = UUID(job["payload"]["user_id"])
        await self.update(tdb, user_id)

    async def update(self, tdb: TenantDB, user_id: UUID) -> bool:
        """Fold the user's messages since the last update into their profile. Returns True if it ran."""
        current = await tdb.profiles.find_one({"_id": user_id}) or {}
        since = current.get("upto") or datetime(1970, 1, 1, tzinfo=UTC)
        conv_ids = await tdb.conversations.distinct("_id", {"user_id": user_id})
        if not conv_ids:
            return False
        recent = (
            await tdb.messages.find(
                {"conversation_id": {"$in": conv_ids}, "created_at": {"$gt": since}},
                {"role": 1, "content": 1, "created_at": 1},
            )
            .sort("created_at", -1)
            .limit(60)
            .to_list()
        )
        if not any(m["role"] == "user" for m in recent):
            return False
        recent.reverse()
        transcript = "\n".join(
            f"{'User' if m['role'] == 'user' else 'Subject 74'}: {re.sub(r'\s?\[\d+\]', '', m['content'])[:1500]}"
            for m in recent
            if m["content"].strip()
        )
        prompt = (
            "<current_profile>\n"
            + json.dumps({"name": current.get("name"), "facts": current.get("facts") or []}, ensure_ascii=False)
            + "\n</current_profile>\n\n<new_messages>\n"
            + transcript
            + "\n</new_messages>\n\nReturn the updated profile as JSON."
        )
        reply = await self.llm.complete(system=UPDATER_SYSTEM, prompt=prompt, max_tokens=3000)
        updated = parse_profile(reply)
        if updated is None:
            raise RuntimeError(f"profile update returned no usable JSON: {reply[:200]!r}")
        await tdb.profiles.update_one(
            {"_id": user_id},
            {"$set": {**updated, "upto": recent[-1]["created_at"], "updated_at": now()}},
            upsert=True,
        )
        log.info("profile updated for user %s: %d facts", user_id, len(updated["facts"]))
        return True
