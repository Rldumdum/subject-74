"""Chat orchestration: store turn -> retrieve docs + past conversations -> stream cited answer -> remember."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from jarvis.adapters.llm import BlockDone, ChatLLM, CitationRef, Completed, SourceDoc, TextDelta
from jarvis.db import Database
from jarvis.domain import Retrieved, User, page_indexes, page_ref, regions
from jarvis.jobs import enqueue
from jarvis.retrieval import Retriever

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are Jarvis, a personal knowledge assistant. Each user message comes with search \
results from the user's own knowledge base: documents they have added (PDFs, Word files, notes) and \
excerpts of your past conversations with them.

How to answer:
- Base anything about the user's documents, records or past conversations on those search results, and \
cite them. Do not invent details, page numbers or quotes.
- If the search results do not contain the answer, say plainly that you could not find it in their \
knowledge base and say what is missing. Do not fill the gap with guesses when the question is about \
their own data.
- Past conversations are a record of what was said, not verified facts. Say so when it matters, e.g. \
"You mentioned on 12 March that...".
- General questions and small talk can be answered from general knowledge; make clear when an answer \
does not come from their sources.
- Be concise and direct. Reply in the language the user writes in."""


class BudgetExceeded(Exception):
    pass


class ConversationNotFound(Exception):
    pass


class ChatService:
    def __init__(
        self, db: Database, retriever: Retriever, llm: ChatLLM, history_messages: int = 20, monthly_budget: int = 0
    ):
        self.db = db
        self.retriever = retriever
        self.llm = llm
        self.history_messages = history_messages
        self.monthly_budget = monthly_budget

    async def stream(self, user: User, message: str, conversation_id: UUID | None = None) -> AsyncIterator[dict]:
        """Yields {"event": ..., "data": {...}} dicts: meta, delta, citation, done | error."""
        message = message.strip()
        conv, history, user_msg_id = await self._start_turn(user, message, conversation_id)
        yield {
            "event": "meta",
            "data": {"conversation_id": str(conv["id"]), "user_message_id": str(user_msg_id), "title": conv["title"]},
        }

        yield {"event": "status", "data": {"stage": "searching"}}
        hits = await self.retriever.search(
            user.tenant_id, _retrieval_query(message, history), exclude_source_id=conv["memory_source_id"]
        )
        yield {"event": "sources", "data": {"sources": [_source_preview(i, h) for i, h in enumerate(hits)]}}
        yield {"event": "status", "data": {"stage": "answering"}}
        docs = [_to_source_doc(h) for h in hits]
        question = f"(Today is {datetime.now(UTC):%A %Y-%m-%d}.)\n\n{message}"
        if not hits:
            question += "\n\n(No matching items were found in the user's knowledge base.)"

        text_parts: list[str] = []
        citations: dict[tuple, dict[str, Any]] = {}
        completed: Completed | None = None
        try:
            async for ev in self.llm.stream_answer(
                system=SYSTEM_PROMPT, history=history, sources=docs, question=question
            ):
                if isinstance(ev, TextDelta):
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
            yield {"event": "error", "data": {"message": _llm_error_message(e)}}
            return

        answer = "".join(text_parts).strip()
        if completed and completed.stop_reason == "refusal":
            answer = answer or "I can't help with that request."
        if not answer:
            answer = "(no answer)"
        cites = sorted(citations.values(), key=lambda c: c["n"])
        assistant_id = await self._finish_turn(user, conv, user_msg_id, answer, cites, completed, message)
        yield {
            "event": "done",
            "data": {
                "message_id": str(assistant_id),
                "conversation_id": str(conv["id"]),
                "citations": cites,
                "stop_reason": completed.stop_reason if completed else None,
                "usage": _usage(completed),
            },
        }

    async def _start_turn(self, user: User, message: str, conversation_id: UUID | None):
        async with self.db.tenant(user.tenant_id) as conn:
            if self.monthly_budget:
                used = await conn.fetchval(
                    "select coalesce(sum(input_tokens + output_tokens), 0) from usage_events"
                    " where created_at >= date_trunc('month', now())"
                )
                if used >= self.monthly_budget:
                    raise BudgetExceeded("Monthly token budget reached for this workspace.")
            if conversation_id:
                conv = await conn.fetchrow(
                    "select id, title, memory_source_id from conversations where id = $1 and user_id = $2",
                    conversation_id,
                    user.id,
                )
                if conv is None:
                    raise ConversationNotFound()
            else:
                conv = await conn.fetchrow(
                    "insert into conversations (tenant_id, user_id, title) values ($1, $2, $3)"
                    " returning id, title, memory_source_id",
                    user.tenant_id,
                    user.id,
                    _title_from(message),
                )
            rows = await conn.fetch(
                "select role, content from (select role, content, created_at from messages"
                " where conversation_id = $1 order by created_at desc limit $2) m order by created_at",
                conv["id"],
                self.history_messages,
            )
            user_msg_id = await conn.fetchval(
                "insert into messages (tenant_id, conversation_id, role, content) values ($1, $2, 'user', $3)"
                " returning id",
                user.tenant_id,
                conv["id"],
                message,
            )
        history = [{"role": r["role"], "content": r["content"]} for r in rows if r["content"].strip()]
        while history and history[0]["role"] != "user":
            history.pop(0)
        return conv, history, user_msg_id

    async def _finish_turn(self, user, conv, user_msg_id, answer, cites, completed, message) -> UUID:
        async with self.db.tenant(user.tenant_id) as conn:
            assistant_id = await conn.fetchval(
                "insert into messages (tenant_id, conversation_id, role, content, citations, usage)"
                " values ($1, $2, 'assistant', $3, $4, $5) returning id",
                user.tenant_id,
                conv["id"],
                answer,
                cites,
                _usage(completed),
            )
            await conn.execute("update conversations set updated_at = now() where id = $1", conv["id"])
            if completed:
                await conn.execute(
                    "insert into usage_events (tenant_id, user_id, kind, model, input_tokens, output_tokens,"
                    " cache_read_tokens) values ($1, $2, 'chat', $3, $4, $5, $6)",
                    user.tenant_id,
                    user.id,
                    completed.model,
                    completed.input_tokens,
                    completed.output_tokens,
                    completed.cache_read_tokens,
                )
            await enqueue(
                conn,
                user.tenant_id,
                "index_turn",
                {
                    "conversation_id": str(conv["id"]),
                    "user_message_id": str(user_msg_id),
                    "assistant_message_id": str(assistant_id),
                },
            )
        return assistant_id

    # ---- read side ----------------------------------------------------------------

    async def conversations(self, user: User, limit: int = 100) -> list[dict[str, Any]]:
        async with self.db.tenant(user.tenant_id) as conn:
            rows = await conn.fetch(
                "select id, title, created_at, updated_at from conversations where user_id = $1"
                " order by updated_at desc limit $2",
                user.id,
                limit,
            )
        return [dict(r) for r in rows]

    async def messages(self, user: User, conversation_id: UUID) -> list[dict[str, Any]] | None:
        async with self.db.tenant(user.tenant_id) as conn:
            owned = await conn.fetchval(
                "select 1 from conversations where id = $1 and user_id = $2", conversation_id, user.id
            )
            if not owned:
                return None
            rows = await conn.fetch(
                "select id, role, content, citations, created_at from messages where conversation_id = $1"
                " order by created_at",
                conversation_id,
            )
        return [dict(r) for r in rows]

    async def rename_conversation(self, user: User, conversation_id: UUID, title: str) -> bool:
        async with self.db.tenant(user.tenant_id) as conn:
            row = await conn.fetchrow(
                "update conversations set title = $3 where id = $1 and user_id = $2 returning memory_source_id",
                conversation_id,
                user.id,
                title.strip()[:120],
            )
            if row and row["memory_source_id"]:
                await conn.execute("update sources set title = $2 where id = $1", row["memory_source_id"], title)
        return row is not None

    async def delete_conversation(self, user: User, conversation_id: UUID) -> bool:
        """Deletes the conversation and its memory (so it's no longer retrievable)."""
        async with self.db.tenant(user.tenant_id) as conn:
            row = await conn.fetchrow(
                "delete from conversations where id = $1 and user_id = $2 returning memory_source_id",
                conversation_id,
                user.id,
            )
            if row is None:
                return False
            if row["memory_source_id"]:
                await conn.execute("delete from sources where id = $1", row["memory_source_id"])
        return True


def _retrieval_query(message: str, history: list[dict[str, Any]]) -> str:
    """Short follow-ups ("and the second one?") borrow the previous user question for context."""
    if len(message.split()) < 6:
        prev = next((m["content"] for m in reversed(history) if m["role"] == "user"), None)
        if prev:
            return f"{prev}\n{message}"
    return message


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


def _to_source_doc(h: Retrieved) -> SourceDoc:
    if h.source_kind == "conversation":
        title = f"Past conversation: {h.context.removeprefix('Conversation: ')}"
    else:
        pages = list(dict.fromkeys(p for b in h.blocks if (p := page_ref(b))))
        title = h.context + (f" (p. {pages[0]}–{pages[-1]})" if len(pages) > 1 else f" (p. {pages[0]})" if pages else "")
    return SourceDoc(source=f"jarvis://chunk/{h.chunk_id}", title=title, blocks=[b["text"] for b in h.blocks])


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
            return "Claude Code CLI not found. Install Claude Code or set JARVIS_CLAUDE_CLI_PATH."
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
