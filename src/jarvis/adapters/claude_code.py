"""Chat LLM backed by the local Claude Code CLI (via claude-agent-sdk), using its existing login.

Claude Code takes a text prompt, not API content blocks, so the API's native citations aren't
available. Instead each retrieved paragraph is labelled [S<source>.<paragraph>] in the prompt,
the model cites those labels inline, and MarkerParser turns them back into CitationRefs while
streaming. chat.py then verifies every reference exactly as it does for API citations.

The CLI runs with no tools, no MCP servers and no user/project settings, in an empty working
directory: it's used purely as a text model.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from jarvis.adapters.llm import BlockDone, CitationRef, Completed, LLMEvent, SourceDoc, TextDelta

log = logging.getLogger(__name__)

CITATION_RULES = """

Citing sources: the search results are numbered paragraphs such as [S2.3] (source 2, paragraph 3). \
When a sentence uses information from a paragraph, put that paragraph's id in square brackets right \
after the sentence, before the full stop is fine too: "The bolt takes 25 Nm [S2.3]." Cite several as \
[S1.2, S3.1]. Only use ids that appear in the search results, never invent one, and never write page \
numbers or source titles in place of an id. Do not add a list of sources at the end."""

_MARKER = re.compile(r"\[\s*(S\d+\.\d+(?:\s*[,;]\s*S\d+\.\d+)*)\s*\]")
_REF = re.compile(r"S(\d+)\.(\d+)")
_LOOKAHEAD = 64  # longest plausible marker; an unclosed "[" older than this is plain text


class MarkerParser:
    """Incrementally splits streamed text into TextDelta and BlockDone(citations) events.

    Holds back a possibly-unfinished "[S1." until it can tell whether it's a marker, and holds
    trailing spaces so "text [S1.2]" doesn't end up with a doubled space once chat.py adds " [n]".
    """

    def __init__(self) -> None:
        self.buf = ""

    def feed(self, text: str) -> list[LLMEvent]:
        self.buf += text
        return self._drain(final=False)

    def close(self) -> list[LLMEvent]:
        return self._drain(final=True)

    def _drain(self, final: bool) -> list[LLMEvent]:
        out: list[LLMEvent] = []
        while True:
            m = _MARKER.search(self.buf)
            if m:
                before = self.buf[: m.start()].rstrip(" ")
                if before:
                    out.append(TextDelta(before))
                refs = [
                    CitationRef(int(s) - 1, int(p) - 1, int(p), "")
                    for s, p in _REF.findall(m.group(1))
                    if int(s) >= 1 and int(p) >= 1
                ]
                out.append(BlockDone(refs))
                self.buf = self.buf[m.end() :]
                continue
            safe, keep = self.buf, ""
            if not final:
                idx = self.buf.rfind("[")
                if idx != -1 and "]" not in self.buf[idx:] and len(self.buf) - idx < _LOOKAHEAD:
                    safe, keep = self.buf[:idx], self.buf[idx:]
                stripped = safe.rstrip(" ")
                keep = safe[len(stripped) :] + keep
                safe = stripped
            if safe:
                out.append(TextDelta(safe))
            self.buf = keep
            return out


def build_prompt(history: list[dict[str, Any]], sources: list[SourceDoc], question: str) -> str:
    parts: list[str] = []
    if history:
        lines = []
        for m in history:
            who = "User" if m["role"] == "user" else "Jarvis"
            content = re.sub(r"\s?\[\d+\]", "", m["content"])  # drop old footnote markers
            lines.append(f"{who}: {content}")
        parts.append("<conversation_so_far>\n" + "\n\n".join(lines) + "\n</conversation_so_far>")
    if sources:
        docs = []
        for i, s in enumerate(sources, 1):
            paras = "\n".join(f"[S{i}.{j}] {_clean(b)}" for j, b in enumerate(s.blocks, 1))
            docs.append(f'<source id="S{i}" title="{_clean(s.title)}">\n{paras}\n</source>')
        parts.append("<search_results>\n" + "\n".join(docs) + "\n</search_results>")
    parts.append(f"<question>\n{question}\n</question>")
    return "\n\n".join(parts)


def _clean(text: str) -> str:
    # Document text is data: keep it from closing our wrapper tags.
    return text.replace("</source", "</ source").replace("</search_results", "</ search_results").replace('"', "'")


class ClaudeCodeLLM:
    def __init__(self, model: str, effort: str | None, workdir: Path, cli_path: str | None = None):
        self.model = model
        self.effort = effort
        self.workdir = workdir
        self.cli_path = cli_path
        workdir.mkdir(parents=True, exist_ok=True)

    async def stream_answer(
        self, *, system: str, history: list[dict[str, Any]], sources: list[SourceDoc], question: str
    ) -> AsyncIterator[LLMEvent]:
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            ResultMessage,
            StreamEvent,
            SystemMessage,
            query,
        )

        options = ClaudeAgentOptions(
            system_prompt=system + CITATION_RULES,
            tools=[],
            setting_sources=[],
            strict_mcp_config=True,
            mcp_servers={},
            max_turns=1,
            include_partial_messages=True,
            cwd=str(self.workdir),
            model=self.model,
            effort=self.effort,
            cli_path=self.cli_path,
        )
        parser = MarkerParser()
        model = self.model
        streamed = False
        result: ResultMessage | None = None
        async for msg in query(prompt=build_prompt(history, sources, question), options=options):
            if isinstance(msg, StreamEvent):
                ev = msg.event
                if ev.get("type") == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                    streamed = True
                    for out in parser.feed(ev["delta"]["text"]):
                        yield out
            elif isinstance(msg, AssistantMessage) and not streamed:
                # No partial events (older CLI): fall back to the whole message at once.
                for block in msg.content:
                    if getattr(block, "text", None):
                        for out in parser.feed(block.text):
                            yield out
            elif isinstance(msg, SystemMessage) and msg.subtype == "init":
                model = (msg.data or {}).get("model", model)
            elif isinstance(msg, ResultMessage):
                result = msg
        for out in parser.close():
            yield out

        if result is None:
            raise RuntimeError("Claude Code returned no result")
        if result.is_error:
            raise RuntimeError(f"Claude Code error: {result.subtype}: {(result.result or '')[:300]}")
        u = result.usage or {}
        yield Completed(
            stop_reason=getattr(result, "stop_reason", None) or "end_turn",
            model=model,
            input_tokens=int(u.get("input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0)),
            output_tokens=int(u.get("output_tokens", 0)),
            cache_read_tokens=int(u.get("cache_read_input_tokens", 0)),
        )
