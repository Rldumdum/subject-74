"""Tools that act on the machine Subject 74 runs on: open a page in the browser, use GitHub (gh CLI).

They act with the host's own browser and GitHub login, so they're only offered to the accounts
listed in SUBJECT74_HOST_TOOLS_USERS (the owner of this machine), never to other tenants.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import webbrowser
from typing import Any
from urllib.parse import urlparse

from subject74.adapters.llm import Tool, ToolError

log = logging.getLogger(__name__)

GH_TIMEOUT_S = 90

# gh commands that read or hand out credentials, or can't be undone.
_GH_BLOCKED = {"auth", "secret", "variable", "ssh-key", "gpg-key", "config", "extension", "alias", "attestation", "codespace"}
_GH_BLOCKED_PAIRS = {("repo", "delete"), ("repo", "archive"), ("release", "delete"), ("run", "delete"), ("cache", "delete")}


def check_gh_args(args: list[str]) -> None:
    if not args:
        raise ToolError("give the gh arguments, e.g. ['repo', 'list', '--limit', '20']")
    words: list[str] = []  # the command words, without flags and the values of -R/--repo/--hostname
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a in ("-R", "--repo", "--hostname"):
            skip = True
        elif not a.startswith("-"):
            words.append(a)
    if args[0] in _GH_BLOCKED or (words and words[0] in _GH_BLOCKED):
        raise ToolError(f"'gh {args[0]}' is not allowed (credentials and settings stay off-limits)")
    if len(words) >= 2 and (words[0], words[1]) in _GH_BLOCKED_PAIRS:
        raise ToolError(f"'gh {words[0]} {words[1]}' is not allowed; ask the user to do it themselves")
    if words and words[0] == "api":
        method = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-X", "--method")), "")
        if method.upper() == "DELETE" or any(a.upper() in ("-XDELETE", "--METHOD=DELETE") for a in args):
            raise ToolError("DELETE requests through 'gh api' are not allowed; ask the user to do it themselves")


async def run_gh(args: list[str], gh: str = "gh") -> str:
    check_gh_args(args)
    exe = shutil.which(gh)
    if exe is None:
        raise ToolError("the GitHub CLI (gh) isn't installed on this machine")
    log.info("gh %s", " ".join(args))
    proc = await asyncio.create_subprocess_exec(
        exe,
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**_env(), "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GH_PAGER": "", "PAGER": ""},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), GH_TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        raise ToolError(f"gh took longer than {GH_TIMEOUT_S}s and was stopped") from None
    text = out.decode(errors="replace").strip()
    if proc.returncode != 0:
        raise ToolError(f"gh exited with {proc.returncode}: {err.decode(errors='replace').strip()[:2000] or text[:2000]}")
    return text or "(done, no output)"


def _env() -> dict[str, str]:
    import os

    return dict(os.environ)


def open_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url if "://" in url else f"https://{url}")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ToolError("only http(s) web addresses can be opened")
    if not webbrowser.open(parsed.geturl(), new=2):
        raise ToolError("no browser is available on this machine")
    return f"Opened {parsed.geturl()} in the user's browser."


def host_tools(gh: str = "gh") -> list[Tool]:
    async def browser(args: dict[str, Any]) -> str:
        return await asyncio.to_thread(open_url, str(args.get("url", "")))

    async def github(args: dict[str, Any]) -> str:
        raw = args.get("args")
        if isinstance(raw, str):
            import shlex

            raw = shlex.split(raw)
        return await run_gh([str(a) for a in raw or []], gh)

    tools = [
        Tool(
            name="open_in_browser",
            description=(
                "Open a web page in the user's own browser on their computer (a new tab), e.g. when they say "
                "'open YouTube' or 'open my GitHub'. Only http(s) URLs. It just opens the page for them to "
                "use; you can't see the page. Use the browser_* tools instead when you need to read or "
                "interact with a page yourself."
            ),
            schema={
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Full URL, e.g. https://www.youtube.com"}},
                "required": ["url"],
            },
            run=browser,
            label="Opening the browser",
        )
    ]
    if shutil.which(gh):
        tools.append(
            Tool(
                name="github",
                description=(
                    "Use GitHub as the user, through the GitHub CLI (gh) logged in on their computer: list and "
                    "read repos, files, issues, pull requests, workflow runs, releases, notifications; search "
                    "code; and, when the user asks, create or comment on issues and PRs. Pass gh's arguments "
                    "as a list, without the leading 'gh': ['repo', 'list', '--limit', '30'], "
                    "['issue', 'list', '-R', 'owner/repo'], ['api', 'repos/owner/repo/contents/README.md'], "
                    "['search', 'repos', 'topic:rag', '--owner', '@me']. Prefer --json output for lists. "
                    "Before anything that changes GitHub (creating, editing, closing, merging, commenting, "
                    "changing visibility), confirm with the user unless they explicitly asked for exactly that. "
                    "Credentials, secrets and deleting repos are blocked."
                ),
                schema={
                    "type": "object",
                    "properties": {
                        "args": {"type": "array", "items": {"type": "string"}, "description": "gh arguments, e.g. ['repo', 'list']"}
                    },
                    "required": ["args"],
                },
                run=github,
                label="Checking GitHub",
            )
        )
    else:
        log.info("gh not found on PATH: the github tool is off")
    return tools
