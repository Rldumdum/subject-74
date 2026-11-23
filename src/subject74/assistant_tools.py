"""The tools Subject 74 has in every chat turn (besides searching the knowledge base).

- update_user_profile: change her memory of the user right away (name, facts to remember/forget).
- create_artifact / create_pdf: make a page, document, diagram, code file or PDF for the chat.
- host tools (owner only): open pages in the browser, GitHub via gh, MCP servers (see host_tools.py
  and mcp_hub.py).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from subject74.adapters.llm import Tool, ToolError
from subject74.artifacts import TEXT_KINDS, ArtifactService
from subject74.db import TenantDB
from subject74.domain import User
from subject74.profile import ProfileService

TOOLS_PROMPT = """

Your tools besides the knowledge base:
- update_user_profile: when the user tells you their name or asks to be called something else, \
asks you to remember something about them, or to forget or correct something you know, update \
your memory of them right away with it (don't just say you will).
- create_artifact and create_pdf: when the user asks you to make something they'll keep or use (a \
document, report, letter, notes, study guide, plan, table, web page, diagram, chart, code file), \
or to "give me a PDF", create it with these tools instead of pasting it all into your reply. It \
appears as a card under your reply that they can open and download. Then reply briefly about what \
you made; don't repeat its content. Quick answers, short snippets and explanations stay in your \
reply."""

HOST_TOOLS_PROMPT = """
- This user owns the computer you run on, and you can act on it for them: open_in_browser opens a \
page in their browser; github uses GitHub as them (gh CLI); tools starting with "playwright_" or \
"browser_" drive a real browser you can see and click through. Use them when asked. Confirm \
before anything that changes things for them (posting, creating, deleting, buying, sending) \
unless they asked for exactly that. Never type passwords or payment details; ask the user to do \
that part themselves."""

VOICE_TOOLS_RULES = """ If you created an artifact or PDF, just say it's in the chat; never read \
code, tables or long text aloud. When you use a tool, a short "okay, on it" is spoken for you."""


def profile_tool(profiles: ProfileService, tdb: TenantDB, user_id: UUID) -> Tool:
    async def run(args: dict[str, Any]) -> str:
        current = await profiles.get(tdb, user_id)
        name = current["name"]
        if "name" in args and args["name"] is not None:
            name = str(args["name"]).strip() or None
        facts = list(current["facts"])
        forget = [str(f).strip().lower() for f in args.get("forget") or [] if str(f).strip()]
        removed = [f for f in facts if any(x in f.lower() or f.lower() in x for x in forget)]
        facts = [f for f in facts if f not in removed]
        added = [str(f).strip() for f in args.get("remember") or [] if str(f).strip()]
        facts += [f for f in added if f.lower() not in {x.lower() for x in facts}]
        saved = await profiles.set(tdb, user_id, name, facts)
        parts = [f"name: {saved['name'] or '(none)'}"]
        if added:
            parts.append(f"remembered {len(added)}")
        if forget:
            parts.append(f"forgot {len(removed)}" + ("" if removed else " (nothing matched)"))
        return "Profile updated: " + ", ".join(parts) + "."

    return Tool(
        name="update_user_profile",
        description=(
            "Update what you remember about the user, immediately. `name`: what to call them (when they tell you "
            "their name or ask to be called something else). `remember`: short facts about them to keep, one "
            "sentence each, no pronouns ('Studies nursing at UP Open University.'). `forget`: facts to remove, "
            "matched loosely against what you know (when they ask you to forget or correct something)."
        ),
        schema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "What to call the user"},
                "remember": {"type": "array", "items": {"type": "string"}},
                "forget": {"type": "array", "items": {"type": "string"}},
            },
        },
        run=run,
        label="Updating what I know about you",
    )


def artifact_tools(
    artifacts: ArtifactService, user: User, conversation_id: UUID, on_created: Callable[[dict[str, Any]], None]
) -> list[Tool]:
    async def create_artifact(args: dict[str, Any]) -> str:
        kind = str(args.get("kind", "")).lower()
        if kind not in TEXT_KINDS:
            raise ToolError(f"kind must be one of {', '.join(TEXT_KINDS)} (use create_pdf for PDFs)")
        try:
            made = await artifacts.create(
                user,
                conversation_id,
                title=str(args.get("title", "")),
                kind=kind,
                content=str(args.get("content", "")),
                language=args.get("language"),
            )
        except ValueError as e:
            raise ToolError(str(e)) from e
        on_created(made)
        return f"Created the {kind} artifact '{made['title']}' ({made['filename']}). The user sees it as a card under your reply."

    async def create_pdf(args: dict[str, Any]) -> str:
        try:
            made = await artifacts.create(
                user, conversation_id, title=str(args.get("title", "")), kind="pdf", content=str(args.get("markdown", ""))
            )
        except ValueError as e:
            raise ToolError(str(e)) from e
        on_created(made)
        return f"Created the PDF '{made['title']}' ({made['size'] // 1024 or 1} KB). The user sees it as a card under your reply."

    return [
        Tool(
            name="create_artifact",
            description=(
                "Make a file for the user, shown as a card in the chat that opens in a side panel and downloads. "
                "kind: 'html' (a complete, self-contained web page: inline CSS/JS, may load libraries from "
                "cdnjs/jsdelivr; good for interactive things, charts, landing pages), 'markdown' (documents, notes, "
                "reports, letters, study guides), 'svg' (diagrams, illustrations), 'code' (a source file; set "
                "`language`, e.g. 'python'). Write the complete content, never placeholders."
            ),
            schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short title, also used as the file name"},
                    "kind": {"type": "string", "enum": list(TEXT_KINDS)},
                    "content": {"type": "string", "description": "The full file content"},
                    "language": {"type": "string", "description": "For kind 'code': the programming language"},
                },
                "required": ["title", "kind", "content"],
            },
            run=create_artifact,
            label="Making that for you",
        ),
        Tool(
            name="create_pdf",
            description=(
                "Make a PDF document for the user from Markdown (headings, paragraphs, bold/italic, lists, tables, "
                "code blocks, quotes; no images), shown as a card in the chat to open and download. Use it when "
                "they ask for a PDF or a printable/shareable document."
            ),
            schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Document title, also used as the file name"},
                    "markdown": {"type": "string", "description": "The full document in Markdown"},
                },
                "required": ["title", "markdown"],
            },
            run=create_pdf,
            label="Making the PDF",
        ),
    ]
