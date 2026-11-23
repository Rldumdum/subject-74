"""Chat LLM port + Claude adapter.

Subject 74 decides per turn whether to look anything up: the model gets a `search_knowledge_base`
tool and answers from its own knowledge unless the question needs the user's documents, notes or
past conversations. Search results go back as `search_result` blocks with citations enabled, one
text block per paragraph. Claude cites (source, start_block_index, end_block_index), which we map
back to chunk -> paragraph -> page, so page numbers are never written by the model.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from anthropic import AsyncAnthropic

SEARCH_TOOL_NAME = "search_knowledge_base"
SEARCH_TOOL_DESCRIPTION = (
    "Search the user's personal knowledge base: the documents they added (PDFs, books, course modules, "
    "Word files, notes, scanned pages) and every past conversation they had with you. Use it only when the "
    "answer depends on their own material or history; answer general questions from your own knowledge. "
    "Write a focused query with the key terms, and resolve pronouns from the conversation "
    "(e.g. 'Eng 157 module definition of a proposal', not 'what does it say')."
)
SEARCH_TOOL_SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string", "description": "What to look for in the user's knowledge base."}},
    "required": ["query"],
}
MAX_TOOL_ROUNDS = 3  # model calls that may use a tool, when the only tool is search
MAX_ACTION_ROUNDS = 15  # ... when it has action tools (driving a browser takes many small steps)
MAX_TOOL_OUTPUT = 20_000  # characters of tool output handed back to the model

log = logging.getLogger(__name__)


@dataclass
class SourceDoc:
    source: str  # stable id, e.g. "subject74://chunk/<uuid>"
    title: str
    blocks: list[str]
    index: int = 0  # position among this turn's sources (0-based); citations refer to it


SearchFn = Callable[[str], Awaitable[list[SourceDoc]]]


@dataclass
class Tool:
    """An action the model can take: update the profile, make a file, open a page, run gh, MCP tools..."""

    name: str  # [a-zA-Z0-9_-]{1,64}
    description: str
    schema: dict[str, Any]  # JSON Schema of the input object
    run: Callable[[dict[str, Any]], Awaitable[str]]  # -> text for the model
    label: str = ""  # shown (and spoken) while it runs, e.g. "Opening the browser"


class ToolError(Exception):
    """An expected tool failure with a message meant for the model (bad input, not allowed, ...)."""


async def run_tool(tool: Tool, args: dict[str, Any]) -> tuple[str, bool]:
    """Run a tool; failures become a message for the model instead of breaking the answer."""
    try:
        return _clip(await tool.run(args or {})), False
    except ToolError as e:
        log.info("tool %s refused: %s", tool.name, e)
        return f"Error: {e}", True
    except Exception as e:  # noqa: BLE001 - reported to the model, which tells the user
        log.warning("tool %s failed", tool.name, exc_info=True)
        return f"Error: the tool failed ({type(e).__name__}: {e})", True


def _clip(text: Any) -> str:
    text = text if isinstance(text, str) else json.dumps(text, default=str)
    return text if len(text) <= MAX_TOOL_OUTPUT else text[:MAX_TOOL_OUTPUT] + "\n[... output truncated]"


@dataclass
class TextDelta:
    text: str


@dataclass
class CitationRef:
    source_index: int
    start_block: int
    end_block: int  # exclusive
    cited_text: str


@dataclass
class BlockDone:
    """A text block finished; `citations` are the sources backing that block."""

    citations: list[CitationRef]


@dataclass
class SearchStarted:
    """The model decided to look something up."""


@dataclass
class SearchFinished:
    """A knowledge-base search ran; its sources are available to cite."""


@dataclass
class ToolStarted:
    """The model is calling an action tool."""

    name: str
    label: str


@dataclass
class ToolFinished:
    name: str
    error: bool = False


@dataclass
class Completed:
    stop_reason: str | None
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int


LLMEvent = TextDelta | BlockDone | SearchStarted | SearchFinished | ToolStarted | ToolFinished | Completed


class ChatLLM(Protocol):
    model: str

    def stream_answer(
        self,
        *,
        system: str,
        history: list[dict[str, Any]],
        question: str,
        search: SearchFn | None = None,
        tools: list[Tool] | None = None,
    ) -> AsyncIterator[LLMEvent]: ...

    async def complete(self, *, system: str, prompt: str, max_tokens: int = 2000) -> str:
        """One-shot, non-streaming text completion (background jobs such as the user profile)."""
        ...


def search_result_blocks(docs: list[SourceDoc]) -> list[dict[str, Any]]:
    return [
        {
            "type": "search_result",
            "source": d.source,
            "title": d.title,
            "content": [{"type": "text", "text": b} for b in d.blocks],
            "citations": {"enabled": True},
        }
        for d in docs
    ]


NO_RESULTS = "No matching items were found in the user's knowledge base."


class ClaudeLLM:
    def __init__(self, model: str, effort: str, max_tokens: int, api_key: str | None = None):
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.client = AsyncAnthropic(api_key=api_key) if api_key else AsyncAnthropic()

    async def stream_answer(
        self,
        *,
        system: str,
        history: list[dict[str, Any]],
        question: str,
        search: SearchFn | None = None,
        tools: list[Tool] | None = None,
    ) -> AsyncIterator[LLMEvent]:
        messages: list[dict[str, Any]] = [*history, {"role": "user", "content": question}]
        actions = {t.name: t for t in tools or []}
        defs = [{"name": t.name, "description": t.description, "input_schema": t.schema} for t in actions.values()]
        if search:
            defs.insert(0, {"name": SEARCH_TOOL_NAME, "description": SEARCH_TOOL_DESCRIPTION, "input_schema": SEARCH_TOOL_SCHEMA})
        max_rounds = MAX_ACTION_ROUNDS if actions else MAX_TOOL_ROUNDS
        index_of: dict[str, int] = {}  # search_result source -> SourceDoc.index
        usage = [0, 0, 0]
        final = None
        for round_ in range(max_rounds + 1):
            extra: dict[str, Any] = {}
            if defs:
                extra["tools"] = defs
                if round_ == max_rounds:  # out of tool calls: answer with what we have
                    extra["tool_choice"] = {"type": "none"}
            async with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=self.max_tokens,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=messages,
                output_config={"effort": self.effort},
                # On a safety-classifier decline, the API re-runs the turn on a fallback model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                **extra,
            ) as stream:
                in_text = False
                cites: list[CitationRef] = []
                async for event in stream:
                    if event.type == "content_block_start":
                        in_text = event.content_block.type == "text"
                        cites = []
                        if event.content_block.type == "tool_use":
                            name = event.content_block.name
                            if name == SEARCH_TOOL_NAME:
                                yield SearchStarted()
                            elif name in actions:
                                yield ToolStarted(name, actions[name].label)
                    elif event.type == "content_block_delta":
                        delta = event.delta
                        if delta.type == "text_delta":
                            yield TextDelta(delta.text)
                        elif delta.type == "citations_delta" and delta.citation.type == "search_result_location":
                            c = delta.citation
                            idx = index_of.get(c.source)
                            if idx is not None:
                                cites.append(CitationRef(idx, c.start_block_index, c.end_block_index, c.cited_text))
                    elif event.type == "content_block_stop" and in_text:
                        yield BlockDone(cites)
                        in_text, cites = False, []
                final = await stream.get_final_message()
            u = final.usage
            usage[0] += u.input_tokens + (u.cache_creation_input_tokens or 0)
            usage[1] += u.output_tokens
            usage[2] += u.cache_read_input_tokens or 0
            if final.stop_reason != "tool_use" or not defs:
                break
            results = []
            searched = False
            for block in final.content:
                if block.type != "tool_use":
                    continue
                args = block.input or {}
                if block.name == SEARCH_TOOL_NAME and search is not None:
                    docs = await search(str(args.get("query", "")))
                    for d in docs:
                        index_of[d.source] = d.index
                    searched = True
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": search_result_blocks(docs) or [{"type": "text", "text": NO_RESULTS}],
                        }
                    )
                elif block.name in actions:
                    text, error = await run_tool(actions[block.name], args)
                    yield ToolFinished(block.name, error)
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": error})
                else:
                    results.append(
                        {"type": "tool_result", "tool_use_id": block.id, "content": f"Unknown tool {block.name}", "is_error": True}
                    )
            if searched:
                yield SearchFinished()
            messages += [
                # Unchanged, so thinking blocks round-trip as the API requires.
                {"role": "assistant", "content": final.content},
                {"role": "user", "content": results},
            ]
        assert final is not None
        yield Completed(
            stop_reason=final.stop_reason,
            model=final.model,
            input_tokens=usage[0],
            output_tokens=usage[1],
            cache_read_tokens=usage[2],
        )

    async def complete(self, *, system: str, prompt: str, max_tokens: int = 2000) -> str:
        msg = await self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": "low"},
        )
        return "".join(b.text for b in msg.content if b.type == "text")
