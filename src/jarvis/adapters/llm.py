"""Chat LLM port + Claude adapter.

Retrieved chunks are sent as `search_result` blocks with citations enabled, one text block
per paragraph. Claude cites (search_result_index, start_block_index, end_block_index), which
we map back to chunk -> paragraph -> page, so page numbers are never written by the model.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

from anthropic import AsyncAnthropic


@dataclass
class SourceDoc:
    source: str  # stable id, e.g. "jarvis://chunk/<uuid>"
    title: str
    blocks: list[str]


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
class Completed:
    stop_reason: str | None
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int


LLMEvent = TextDelta | BlockDone | Completed


class ChatLLM(Protocol):
    model: str

    def stream_answer(
        self, *, system: str, history: list[dict[str, Any]], sources: list[SourceDoc], question: str
    ) -> AsyncIterator[LLMEvent]: ...


def build_user_content(sources: list[SourceDoc], question: str) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [
        {
            "type": "search_result",
            "source": s.source,
            "title": s.title,
            "content": [{"type": "text", "text": b} for b in s.blocks],
            "citations": {"enabled": True},
        }
        for s in sources
    ]
    content.append({"type": "text", "text": question})
    return content


class ClaudeLLM:
    def __init__(self, model: str, effort: str, max_tokens: int, api_key: str | None = None):
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.client = AsyncAnthropic(api_key=api_key) if api_key else AsyncAnthropic()

    async def stream_answer(
        self, *, system: str, history: list[dict[str, Any]], sources: list[SourceDoc], question: str
    ) -> AsyncIterator[LLMEvent]:
        messages = [*history, {"role": "user", "content": build_user_content(sources, question)}]
        async with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=messages,
            output_config={"effort": self.effort},
            # On a safety-classifier decline, the API re-runs the turn on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            in_text = False
            cites: list[CitationRef] = []
            async for event in stream:
                if event.type == "content_block_start":
                    in_text = event.content_block.type == "text"
                    cites = []
                elif event.type == "content_block_delta":
                    delta = event.delta
                    if delta.type == "text_delta":
                        yield TextDelta(delta.text)
                    elif delta.type == "citations_delta" and delta.citation.type == "search_result_location":
                        c = delta.citation
                        cites.append(
                            CitationRef(c.search_result_index, c.start_block_index, c.end_block_index, c.cited_text)
                        )
                elif event.type == "content_block_stop" and in_text:
                    yield BlockDone(cites)
                    in_text, cites = False, []
            final = await stream.get_final_message()
        u = final.usage
        yield Completed(
            stop_reason=final.stop_reason,
            model=final.model,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_input_tokens or 0,
        )
