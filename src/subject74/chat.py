"""Chat orchestration: store turn -> answer (searching the knowledge base only when needed) -> remember."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from subject74.adapters.llm import (
    BlockDone,
    ChatLLM,
    CitationRef,
    Completed,
    SearchFinished,
    SearchStarted,
    SourceDoc,
    TextDelta,
    Tool,
    ToolFinished,
    ToolStarted,
)
from subject74.artifacts import ArtifactService
from subject74.assistant_tools import HOST_TOOLS_PROMPT, TOOLS_PROMPT, VOICE_TOOLS_RULES, artifact_tools, profile_tool
from subject74.db import Database, now, out
from subject74.domain import Retrieved, User, page_indexes, page_ref, regions
from subject74.ingestion.pipeline import memory_source_id
from subject74.jobs import enqueue, enqueue_debounced
from subject74.profile import ProfileService, render
from subject74.retrieval import Retriever

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are Subject 74, a personal AI assistant: one person's own companion for learning, \
work and everyday life. You talk with them by text and by voice, and you remember them across \
conversations.

How you are with them:
- Warm, friendly and on their side, like a smart friend who knows them well, never like a \
customer-service bot. Light humour is welcome; flattery and filler ("Great question!") are not.
- Personal: use what you know about them (below) naturally. Use their name now and then, connect \
answers to their studies, work and goals, and follow up on things they told you before. Don't \
recite their profile back to them.
- Interested in them: when it fits, ask a short follow-up question, and pick up on things worth \
remembering (their name, what they study or do, people, plans, preferences).
- Reply in the language they use, including mixes like Taglish.
- Be concise and direct; go deeper when they ask.

Your knowledge base (the search_knowledge_base tool) holds the documents they added (books, course \
modules, notes, scans) and every past conversation with you:
- Answer from your own knowledge whenever you can. Small talk, general knowledge, explanations, \
advice, brainstorming and reasoning need no search.
- Search when the answer depends on their own material or history: their documents, modules, notes \
or files ("my notes", "according to my module", "in the book I uploaded"), something they told you \
before ("what did I say about...", "do you remember..."), or specific facts about their life, work \
or courses that you don't know. If a general question might be better answered from their material, \
answer it and offer to check their documents.
- Search before you start writing the answer. When you use results, cite them, and never invent \
details, page numbers or quotes. If the search finds nothing, say so briefly, then help from general \
knowledge if you can, saying that's where it comes from.
- Past conversations are a record of what was said, not verified facts; say so when it matters \
("You mentioned on 12 March that...")."""

VOICE_RULES = """

This turn is a voice conversation: the user spoke (their words were transcribed by speech \
recognition, so expect small transcription errors) and your reply will be read aloud. Answer in one \
to three short spoken sentences of plain prose: no markdown, lists, headings, tables, URLs or emoji. \
While you think, search or use a tool, casual small talk is spoken for you, followed by a short \
lead-in such as "Okay, found it.", so start straight with the answer itself: no "Okay", "So", \
"Alright" or filler of your own. Cite sources the usual way; citations are shown on screen and not read aloud. Offer to go into more \
detail rather than reading long passages. If the user is saying goodbye or ending the call, reply \
with one short, warm goodbye sentence (the call ends after it); don't ask a question."""


def build_system(profile: dict[str, Any] | None, voice: bool, *, tools: bool = False, host: bool = False) -> str:
    return (
        SYSTEM_PROMPT
        + (TOOLS_PROMPT if tools else "")
        + (HOST_TOOLS_PROMPT if host else "")
        + render(profile)
        + (VOICE_RULES + (VOICE_TOOLS_RULES if tools else "") if voice else "")
    )


class BudgetExceeded(Exception):
    pass


class ConversationNotFound(Exception):
    pass


class ChatService:
    def __init__(
        self,
        db: Database,
        retriever: Retriever,
        llm: ChatLLM,
        history_messages: int = 20,
        monthly_budget: int = 0,
        voice_llm: ChatLLM | None = None,
        profiles: ProfileService | None = None,
        profile_delay: timedelta = timedelta(seconds=90),
        artifacts: ArtifactService | None = None,
        host_tools: Callable[[User], list[Tool]] | None = None,
    ):
        self.db = db
        self.retriever = retriever
        self.llm = llm
        self.voice_llm = voice_llm or llm
        self.history_messages = history_messages
        self.monthly_budget = monthly_budget
        self.profiles = profiles
        self.profile_delay = profile_delay
        self.artifacts = artifacts
        self.host_tools = host_tools
        self._background: set[asyncio.Task] = set()

    def _tools(self, user: User, conv_id: UUID, made: list[dict[str, Any]]) -> tuple[list[Tool], bool]:
        """This turn's action tools, and whether the host (owner-only) tools are among them."""
        tools: list[Tool] = []
        if self.profiles:
            tools.append(profile_tool(self.profiles, self.db.tenant(user.tenant_id), user.id))
        if self.artifacts:
            tools += artifact_tools(self.artifacts, user, conv_id, made.append)
        host = self.host_tools(user) if self.host_tools else []
        return tools + host, bool(host)

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Run to completion even though the request that started it is gone."""
        task = asyncio.ensure_future(coro)
        self._background.add(task)

        def done(t: asyncio.Task) -> None:
            self._background.discard(t)
            if not t.cancelled() and t.exception():
                log.error("background save failed", exc_info=t.exception())

        task.add_done_callback(done)

    async def stream(
        self, user: User, message: str, conversation_id: UUID | None = None, *, voice: bool = False
    ) -> AsyncIterator[dict]:
        """Yields {"event": ..., "data": {...}} dicts: meta, status, [sources], delta, citation, done | error.

        The model searches the knowledge base only when the question needs the user's own material;
        `sources` is sent after each search. voice=True: the turn came from speech and the answer
        will be spoken, so the prompt asks for short conversational prose and a faster model answers.
        Every turn is recorded: if the client goes away mid-answer, the question and the partial
        answer are still saved and indexed into memory.
        """
        message = message.strip()
        conv, history, user_msg_id, profile = await self._start_turn(user, message, conversation_id, voice)
        yield {
            "event": "meta",
            "data": {"conversation_id": str(conv["_id"]), "user_message_id": str(user_msg_id), "title": conv["title"]},
        }
        yield {"event": "status", "data": {"stage": "thinking"}}

        hits: list[Retrieved] = []
        seen: dict[UUID, int] = {}
        # This conversation's own memory is already in the history.
        exclude = conv.get("memory_source_id") or memory_source_id(conv["_id"])

        async def search(query: str) -> list[SourceDoc]:
            found = await self.retriever.search(user.tenant_id, query.strip() or message, exclude_source_id=exclude)
            docs = []
            for h in found:
                idx = seen.get(h.chunk_id)
                if idx is None:
                    idx = seen[h.chunk_id] = len(hits)
                    hits.append(h)
                docs.append(_to_source_doc(h, idx))
            log.info("knowledge-base search %r: %d results", query, len(found))
            return docs

        question = f"(Today is {datetime.now(UTC):%A %Y-%m-%d}.)\n\n{message}"
        made: list[dict[str, Any]] = []  # artifacts created this turn
        sent = 0
        tools, host = self._tools(user, conv["_id"], made)
        text_parts: list[str] = []
        citations: dict[tuple, dict[str, Any]] = {}
        completed: Completed | None = None
        llm = self.voice_llm if voice else self.llm

        def partial() -> tuple[str, list[dict[str, Any]]]:
            return "".join(text_parts).strip(), sorted(citations.values(), key=lambda c: c["n"])

        try:
            async for ev in llm.stream_answer(
                system=build_system(profile, voice, tools=bool(tools), host=host),
                history=history,
                question=question,
                search=search,
                tools=tools,
            ):
                if isinstance(ev, SearchStarted):
                    yield {"event": "status", "data": {"stage": "searching"}}
                elif isinstance(ev, ToolStarted):
                    yield {"event": "status", "data": {"stage": "tool", "tool": ev.name, "label": ev.label}}
                elif isinstance(ev, ToolFinished):
                    while sent < len(made):
                        yield {"event": "artifact", "data": made[sent]}
                        sent += 1
                    yield {"event": "status", "data": {"stage": "thinking"}}
                    if text_parts and not text_parts[-1][-1:].isspace():
                        text_parts.append(" ")
                        yield {"event": "delta", "data": {"text": " "}}
                elif isinstance(ev, SearchFinished):
                    yield {"event": "sources", "data": {"sources": [_source_preview(i, h) for i, h in enumerate(hits)]}}
                    yield {"event": "status", "data": {"stage": "answering"}}
                    if text_parts and not text_parts[-1][-1:].isspace():  # "Let me check." + answer
                        text_parts.append(" ")
                        yield {"event": "delta", "data": {"text": " "}}
                elif isinstance(ev, TextDelta):
                    text_parts.append(ev.text)
                    yield {"event": "delta", "data": {"text": ev.text}}
                elif isinstance(ev, BlockDone):
                    markers = []
                    for ref in merge_adjacent(ev.citations):
                        cite = _resolve_citation(ref, hits)
                        if cite is None:
                            continue  # out-of-range reference: drop rather than show a wrong source
                        key = (cite["chunk_id"], ref.start_block, ref.end_block)
                        if key not in citations:
                            citations[key] = {"n": len(citations) + 1, **cite}
                            yield {"event": "citation", "data": citations[key]}
                        marker = f"[{citations[key]['n']}]"
                        if marker not in markers:
                            markers.append(marker)
                    if markers:
                        text = " " + "".join(markers)
                        text_parts.append(text)
                        yield {"event": "delta", "data": {"text": text}}
                elif isinstance(ev, Completed):
                    completed = ev
        except Exception as e:
            log.exception("LLM call failed")
            answer, cites = partial()
            self._spawn(self._finish_turn(user, conv, user_msg_id, answer, cites, completed, interrupted=True, voice=voice, artifacts=made))
            yield {"event": "error", "data": {"message": _llm_error_message(e)}}
            return
        except BaseException:
            # The client went away mid-answer (closed the tab, or the user spoke over a voice
            # reply). Keep what was said: the question and the partial answer, both remembered.
            answer, cites = partial()
            self._spawn(self._finish_turn(user, conv, user_msg_id, answer, cites, completed, interrupted=True, voice=voice, artifacts=made))
            raise

        answer, cites = partial()
        if completed and completed.stop_reason == "refusal":
            answer = answer or "I can't help with that request."
        if not answer:
            answer = "Here you go." if made else "(no answer)"
        assistant_id = await self._finish_turn(user, conv, user_msg_id, answer, cites, completed, voice=voice, artifacts=made)
        yield {
            "event": "done",
            "data": {
                "message_id": str(assistant_id) if assistant_id else None,
                "conversation_id": str(conv["_id"]),
                "citations": cites,
                "artifacts": made,
                "stop_reason": completed.stop_reason if completed else None,
                "usage": _usage(completed),
            },
        }

    async def _start_turn(self, user: User, message: str, conversation_id: UUID | None, voice: bool = False):
        tdb = self.db.tenant(user.tenant_id)
        if self.monthly_budget:
            month = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            agg = await tdb.usage_events.aggregate(
                [
                    {"$match": {"created_at": {"$gte": month}}},
                    {"$group": {"_id": None, "n": {"$sum": {"$add": ["$input_tokens", "$output_tokens"]}}}},
                ]
            )
            if agg and agg[0]["n"] >= self.monthly_budget:
                raise BudgetExceeded("Monthly token budget reached for this workspace.")
        if conversation_id:
            conv = await tdb.conversations.find_one({"_id": conversation_id, "user_id": user.id})
            if conv is None:
                raise ConversationNotFound()
        else:
            conv = {
                "_id": uuid.uuid4(),
                "user_id": user.id,
                "title": _title_from(message),
                "memory_source_id": None,
                "created_at": now(),
                "updated_at": now(),
            }
            await tdb.conversations.insert_one(conv)
        recent = (
            await tdb.messages.find({"conversation_id": conv["_id"]}, {"role": 1, "content": 1, "created_at": 1})
            .sort("created_at", -1)
            .limit(self.history_messages)
            .to_list()
        )
        user_msg_id = uuid.uuid4()
        await tdb.messages.insert_one(
            {
                "_id": user_msg_id,
                "conversation_id": conv["_id"],
                "role": "user",
                "content": message,
                "citations": [],
                **({"voice": True} if voice else {}),
                "created_at": now(),
            }
        )
        history = [{"role": r["role"], "content": r["content"]} for r in reversed(recent) if r["content"].strip()]
        while history and history[0]["role"] != "user":
            history.pop(0)
        profile = await self.profiles.get(tdb, user.id) if self.profiles else None
        return conv, history, user_msg_id, profile

    async def _finish_turn(
        self,
        user,
        conv,
        user_msg_id,
        answer,
        cites,
        completed,
        *,
        interrupted: bool = False,
        voice: bool = False,
        artifacts: list[dict[str, Any]] | None = None,
    ) -> UUID | None:
        tdb = self.db.tenant(user.tenant_id)
        assistant_id = None
        if artifacts and not answer:
            answer = "Here you go."
        if answer:
            assistant_id = uuid.uuid4()
            await tdb.messages.insert_one(
                {
                    "_id": assistant_id,
                    "conversation_id": conv["_id"],
                    "role": "assistant",
                    "content": answer,
                    "citations": cites,
                    "usage": _usage(completed),
                    **({"artifacts": artifacts} if artifacts else {}),
                    **({"interrupted": True} if interrupted else {}),
                    **({"voice": True} if voice else {}),
                    "created_at": now(),
                }
            )
        await tdb.conversations.update_one({"_id": conv["_id"]}, {"$set": {"updated_at": now()}})
        if completed:
            await tdb.usage_events.insert_one(
                {
                    "user_id": user.id,
                    "kind": "chat",
                    "model": completed.model,
                    "input_tokens": completed.input_tokens,
                    "output_tokens": completed.output_tokens,
                    "cache_read_tokens": completed.cache_read_tokens,
                    "created_at": now(),
                }
            )
        await enqueue(
            tdb,
            "index_turn",
            {
                "conversation_id": str(conv["_id"]),
                "user_message_id": str(user_msg_id),
                "assistant_message_id": str(assistant_id) if assistant_id else None,
            },
        )
        if self.profiles:
            await enqueue_debounced(
                tdb, "update_profile", f"profile:{user.id}", {"user_id": str(user.id)}, self.profile_delay
            )
        return assistant_id

    # ---- read side ----------------------------------------------------------------

    async def conversations(self, user: User, limit: int = 100) -> list[dict[str, Any]]:
        cursor = (
            self.db.tenant(user.tenant_id)
            .conversations.find({"user_id": user.id}, {"title": 1, "created_at": 1, "updated_at": 1})
            .sort("updated_at", -1)
            .limit(limit)
        )
        return [out(d) async for d in cursor]

    async def messages(self, user: User, conversation_id: UUID) -> list[dict[str, Any]] | None:
        tdb = self.db.tenant(user.tenant_id)
        if not await tdb.conversations.find_one({"_id": conversation_id, "user_id": user.id}, {"_id": 1}):
            return None
        cursor = tdb.messages.find(
            {"conversation_id": conversation_id}, {"role": 1, "content": 1, "citations": 1, "artifacts": 1, "voice": 1, "interrupted": 1, "created_at": 1}
        ).sort("created_at", 1)
        return [out(d) async for d in cursor]

    async def rename_conversation(self, user: User, conversation_id: UUID, title: str) -> bool:
        tdb = self.db.tenant(user.tenant_id)
        conv = await tdb.conversations.find_one_and_update(
            {"_id": conversation_id, "user_id": user.id}, {"$set": {"title": title.strip()[:120]}}
        )
        if conv and conv.get("memory_source_id"):
            await tdb.sources.update_one({"_id": conv["memory_source_id"]}, {"$set": {"title": title.strip()[:120]}})
        return conv is not None

    async def delete_conversation(self, user: User, conversation_id: UUID) -> bool:
        """Deletes the conversation, its messages and its memory (so it's no longer retrievable)."""
        tdb = self.db.tenant(user.tenant_id)
        conv = await tdb.conversations.find_one_and_delete({"_id": conversation_id, "user_id": user.id})
        if conv is None:
            return False
        await tdb.messages.delete_many({"conversation_id": conversation_id})
        memory = conv.get("memory_source_id") or memory_source_id(conversation_id)
        await tdb.sources.delete_many({"_id": memory})
        await tdb.chunks.delete_many({"source_id": memory})
        return True


def _source_preview(i: int, h: Retrieved) -> dict[str, Any]:
    return {
        "index": i + 1,
        "chunk_id": str(h.chunk_id),
        "source_id": str(h.source_id),
        "source_kind": h.source_kind,
        "title": h.source_title,
        "pages": list(dict.fromkeys(p for b in h.blocks if (p := page_ref(b)))),
        "page_indexes": page_indexes(h.blocks),
        "regions": regions(h.blocks),
        "snippet": h.body[:280],
        "conversation_id": h.meta.get("conversation_id"),
    }


def _to_source_doc(h: Retrieved, index: int = 0) -> SourceDoc:
    if h.source_kind == "conversation":
        title = f"Past conversation: {h.context.removeprefix('Conversation: ')}"
    else:
        pages = list(dict.fromkeys(p for b in h.blocks if (p := page_ref(b))))
        title = h.context + (f" (p. {pages[0]}–{pages[-1]})" if len(pages) > 1 else f" (p. {pages[0]})" if pages else "")
    return SourceDoc(source=f"subject74://chunk/{h.chunk_id}", title=title, blocks=[b["text"] for b in h.blocks], index=index)


def merge_adjacent(refs: list[CitationRef]) -> list[CitationRef]:
    """[S1.4, S1.5, S1.6] -> one citation spanning paragraphs 4-6 (OCR'd forms cite many short lines)."""
    out: list[CitationRef] = []
    for ref in sorted(refs, key=lambda r: (r.source_index, r.start_block)):
        last = out[-1] if out else None
        if last and last.source_index == ref.source_index and ref.start_block <= last.end_block:
            out[-1] = CitationRef(last.source_index, last.start_block, max(last.end_block, ref.end_block), "")
        else:
            out.append(ref)
    return out


def _resolve_citation(ref, hits: list[Retrieved]) -> dict[str, Any] | None:
    if not 0 <= ref.source_index < len(hits):
        return None
    hit = hits[ref.source_index]
    if not 0 <= ref.start_block < ref.end_block <= len(hit.blocks):
        return None
    blocks = hit.blocks[ref.start_block : ref.end_block]
    return {
        "chunk_id": str(hit.chunk_id),
        "source_id": str(hit.source_id),
        "source_kind": hit.source_kind,
        "title": hit.source_title,
        "pages": list(dict.fromkeys(p for b in blocks if (p := page_ref(b)))),
        "page_indexes": page_indexes(blocks),
        "regions": regions(blocks),
        "ocr": any(b.get("origin") == "ocr" for b in blocks),
        "cited_text": "\n\n".join(b["text"] for b in blocks),
        "conversation_id": hit.meta.get("conversation_id"),
        "at": hit.meta.get("at"),
    }


def _llm_error_message(e: Exception) -> str:
    import anthropic

    try:
        from claude_agent_sdk import CLIConnectionError, CLINotFoundError, ProcessError

        if isinstance(e, CLINotFoundError):
            return "Claude Code CLI not found. Install Claude Code or set SUBJECT74_CLAUDE_CLI_PATH."
        if isinstance(e, (CLIConnectionError, ProcessError)):
            return "Claude Code failed to run. Check that you're logged in (`claude` then /login) and try again."
    except ImportError:
        pass
    if str(e).startswith("Claude Code error"):
        return str(e)
    if isinstance(e, anthropic.AuthenticationError) or "authentication method" in str(e):
        return "Claude API key is missing or invalid. Set ANTHROPIC_API_KEY in .env and restart."
    if isinstance(e, anthropic.RateLimitError):
        return "Rate limited by the model provider. Try again in a moment."
    if isinstance(e, anthropic.APIConnectionError):
        return "Couldn't reach the model provider. Check the network and try again."
    if isinstance(e, anthropic.APIStatusError):
        return f"The model provider returned an error ({e.status_code})."
    return f"The model call failed ({type(e).__name__})."


def _title_from(message: str) -> str:
    title = " ".join(message.split())
    return title if len(title) <= 60 else title[:57].rstrip() + "..."


def _usage(c: Completed | None) -> dict[str, Any] | None:
    if c is None:
        return None
    return {
        "model": c.model,
        "input_tokens": c.input_tokens,
        "output_tokens": c.output_tokens,
        "cache_read_tokens": c.cache_read_tokens,
    }
