"""Chat LLM backed by the local Claude Code CLI (via claude-agent-sdk), using its existing login.

Claude Code takes a text prompt, not API content blocks, so the API's native citations aren't
available. Instead the knowledge-base tool returns each paragraph labelled [S<source>.<paragraph>],
the model cites those labels inline, and MarkerParser turns them back into CitationRefs while
streaming. chat.py then verifies every reference exactly as it does for API citations.

The CLI runs with no built-in tools (no Bash, Read, ...), no user/project settings and in an empty
working directory. Its only tools are Subject 74's own, served by an in-process MCP server: the
knowledge-base search and the turn's action tools (profile, artifacts, and for the owner the
browser/GitHub/MCP tools, which Subject 74 runs itself).
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from subject74.adapters.llm import (
    MAX_ACTION_ROUNDS,
    MAX_TOOL_ROUNDS,
    NO_RESULTS,
    SEARCH_TOOL_DESCRIPTION,
    SEARCH_TOOL_NAME,
    BlockDone,
    CitationRef,
    Completed,
    LLMEvent,
    SearchFinished,
    SearchFn,
    SearchStarted,
    SourceDoc,
    TextDelta,
    Tool,
    ToolFinished,
    ToolStarted,
    run_tool,
)

SERVER = "subject74"  # the in-process MCP server's name; its tools are mcp__subject74__<name>

log = logging.getLogger(__name__)

CITATION_RULES = """

Citing sources: knowledge-base search results are numbered paragraphs such as [S2.3] (source 2, paragraph 3). \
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


def build_prompt(history: list[dict[str, Any]], question: str) -> str:
    parts: list[str] = []
    if history:
        lines = []
        for m in history:
            who = "User" if m["role"] == "user" else "Subject 74"
            content = re.sub(r"\s?\[\d+\]", "", m["content"])  # drop old footnote markers
            lines.append(f"{who}: {content}")
        parts.append("<conversation_so_far>\n" + "\n\n".join(lines) + "\n</conversation_so_far>")
    parts.append(f"<question>\n{question}\n</question>")
    return "\n\n".join(parts)


def format_results(docs: list[SourceDoc]) -> str:
    """Tool output: paragraphs labelled with the ids the model cites ([S<index+1>.<paragraph>])."""
    if not docs:
        return NO_RESULTS
    out = []
    for d in docs:
        i = d.index + 1
        paras = "\n".join(f"[S{i}.{j}] {_clean(b)}" for j, b in enumerate(d.blocks, 1))
        out.append(f'<source id="S{i}" title="{_clean(d.title)}">\n{paras}\n</source>')
    return "<search_results>\n" + "\n".join(out) + "\n</search_results>"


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

    def _options(self, system: str, **kw: Any):
        from claude_agent_sdk import ClaudeAgentOptions

        return ClaudeAgentOptions(
            system_prompt=system,
            tools=[],  # no built-in tools (Read, Bash, ...)
            setting_sources=[],
            strict_mcp_config=True,
            cwd=str(self.workdir),
            model=self.model,
            effort=self.effort,
            cli_path=self.cli_path,
            **kw,
        )

    async def stream_answer(
        self,
        *,
        system: str,
        history: list[dict[str, Any]],
        question: str,
        search: SearchFn | None = None,
        tools: list[Tool] | None = None,
    ) -> AsyncIterator[LLMEvent]:
        from claude_agent_sdk import (
            AssistantMessage,
            ResultMessage,
            StreamEvent,
            SystemMessage,
            create_sdk_mcp_server,
            query,
            tool,
        )

        searches_done = 0
        finished: list[ToolFinished] = []  # action tools that ran since the last message
        sdk_tools = []
        actions = {t.name: t for t in tools or []}
        if search is not None:

            @tool(SEARCH_TOOL_NAME, SEARCH_TOOL_DESCRIPTION, {"query": str})
            async def search_tool(args: dict[str, Any]) -> dict[str, Any]:
                nonlocal searches_done
                try:
                    text = format_results(await search(str(args.get("query", ""))))
                except Exception:
                    log.exception("knowledge-base search failed")
                    text = "The knowledge-base search failed; answer without it and say so."
                searches_done += 1
                return {"content": [{"type": "text", "text": text}]}

            sdk_tools.append(search_tool)

        def wrap(t: Tool):
            @tool(t.name, t.description, t.schema)
            async def action(args: dict[str, Any]) -> dict[str, Any]:
                text, error = await run_tool(t, args)
                finished.append(ToolFinished(t.name, error))
                return {"content": [{"type": "text", "text": text}], "is_error": error}

            return action

        sdk_tools += [wrap(t) for t in actions.values()]
        mcp = {SERVER: create_sdk_mcp_server(SERVER, tools=sdk_tools)} if sdk_tools else {}
        allowed = [f"mcp__{SERVER}__{t.name}" for t in sdk_tools]

        options = self._options(
            system + CITATION_RULES,
            mcp_servers=mcp,
            allowed_tools=allowed,
            max_turns=(MAX_ACTION_ROUNDS if actions else MAX_TOOL_ROUNDS) + 1,
            include_partial_messages=True,
        )
        parser = MarkerParser()
        model = self.model
        streamed = False
        reported = 0
        result = None
        async for msg in query(prompt=build_prompt(history, question), options=options):
            if searches_done > reported or finished:  # a tool ran since the last message
                for out in parser.close():
                    yield out
                if searches_done > reported:
                    reported = searches_done
                    yield SearchFinished()
                while finished:
                    yield finished.pop(0)
            if isinstance(msg, StreamEvent):
                ev = msg.event
                block = ev.get("content_block") or {}
                if ev.get("type") == "content_block_start" and block.get("type") == "tool_use":
                    for out in parser.close():
                        yield out
                    name = str(block.get("name", "")).removeprefix(f"mcp__{SERVER}__")
                    if name in actions:
                        yield ToolStarted(name, actions[name].label)
                    else:
                        yield SearchStarted()
                elif ev.get("type") == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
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

    async def complete(self, *, system: str, prompt: str, max_tokens: int = 2000) -> str:
        from claude_agent_sdk import AssistantMessage, ResultMessage, query

        parts: list[str] = []
        result = None
        async for msg in query(prompt=prompt, options=self._options(system, mcp_servers={}, max_turns=1)):
            if isinstance(msg, AssistantMessage):
                parts += [b.text for b in msg.content if getattr(b, "text", None)]
            elif isinstance(msg, ResultMessage):
                result = msg
        if result is not None and result.is_error:
            raise RuntimeError(f"Claude Code error: {result.subtype}: {(result.result or '')[:300]}")
        return "".join(parts) or (getattr(result, "result", None) or "")
