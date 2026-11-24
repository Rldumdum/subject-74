"""MCP servers Subject 74 can use (e.g. Playwright to drive a browser), configured in mcp.json.

Same format as Claude Code / Claude Desktop:

    {"mcpServers": {"playwright": {"command": "npx", "args": ["-y", "@playwright/mcp@0.0.86"]}}}

Each server is started once, when the API starts, and kept running, so state survives between
turns (a browser opened in one message is still open in the next). Its tools become Subject 74
tools named "<server>_<tool>". Like the other host tools they act on this machine, so only the
accounts in SUBJECT74_HOST_TOOLS_USERS get them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any

from subject74.adapters.llm import Tool, ToolError

log = logging.getLogger(__name__)

CALL_TIMEOUT_S = 120
START_TIMEOUT_S = 120  # first run of an npx server downloads it


def tool_name(server: str, tool: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", f"{server}_{tool}")[:64]


def load_config(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    servers = data.get("mcpServers", data) if isinstance(data, dict) else {}
    return {
        name: spec
        for name, spec in servers.items()
        if isinstance(spec, dict) and spec.get("command") and not spec.get("disabled")
    }


class McpServer:
    def __init__(self, name: str, spec: dict[str, Any]):
        self.name = name
        self.spec = spec
        self.session = None
        self.tools: list[Any] = []
        self.ready = asyncio.Event()
        self.error: str | None = None
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"mcp:{self.name}")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, 10)
            except (TimeoutError, Exception):  # noqa: BLE001 - shutting down
                self._task.cancel()

    async def _run(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        command = shutil.which(self.spec["command"]) or self.spec["command"]
        params = StdioServerParameters(
            command=command,
            args=[str(a) for a in self.spec.get("args", [])],
            env={**os.environ, **{k: str(v) for k, v in (self.spec.get("env") or {}).items()}},
            cwd=self.spec.get("cwd"),
        )
        try:
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await asyncio.wait_for(session.initialize(), START_TIMEOUT_S)
                self.tools = (await session.list_tools()).tools
                self.session = session
                self.ready.set()
                log.info("MCP server %s ready: %d tools", self.name, len(self.tools))
                await self._stop.wait()
        except Exception as e:  # noqa: BLE001 - a broken server just isn't offered
            self.error = f"{type(e).__name__}: {e}"
            log.warning("MCP server %s failed: %s", self.name, self.error)
        finally:
            self.session = None
            self.ready.set()

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        if self.session is None:
            raise ToolError(f"the {self.name} server isn't running ({self.error or 'stopped'})")
        result = await self.session.call_tool(tool, args, read_timeout_seconds=CALL_TIMEOUT_S)
        parts = []
        for item in getattr(result, "content", None) or []:
            kind = getattr(item, "type", "")
            if kind == "text":
                parts.append(item.text)
            elif kind == "image":
                parts.append("[image]")
            elif kind == "resource":
                parts.append(getattr(item.resource, "text", None) or f"[resource {getattr(item.resource, 'uri', '')}]")
        text = "\n".join(parts) or "(no output)"
        if getattr(result, "isError", False):
            log.warning("tool %s.%s failed: %s", self.name, tool, text[:500])
            raise ToolError(text[:4000])
        return text


class McpHub:
    def __init__(self, config_path: Path):
        self.config_path = config_path
        self.servers: dict[str, McpServer] = {}

    def start(self) -> None:
        try:
            config = load_config(self.config_path)
        except (OSError, json.JSONDecodeError) as e:
            log.warning("could not read %s: %s", self.config_path, e)
            return
        for name, spec in config.items():
            server = McpServer(name, spec)
            self.servers[name] = server
            server.start()
        if config:
            log.info("starting MCP servers from %s: %s", self.config_path, ", ".join(config))

    async def stop(self) -> None:
        await asyncio.gather(*(s.stop() for s in self.servers.values()), return_exceptions=True)

    def status(self) -> dict[str, Any]:
        return {
            name: {"ready": s.session is not None, "tools": len(s.tools), "error": s.error}
            for name, s in self.servers.items()
        }

    def tools(self) -> list[Tool]:
        out: list[Tool] = []
        for server in self.servers.values():
            if server.session is None:
                continue
            for t in server.tools:
                out.append(
                    Tool(
                        name=tool_name(server.name, t.name),
                        description=f"[{server.name}] {t.description or t.name}"[:1024],
                        schema=_schema(getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)),
                        run=_caller(server, t.name),
                        label=_label(server.name, t.name),
                    )
                )
        return out


def _caller(server: McpServer, tool: str):
    async def run(args: dict[str, Any]) -> str:
        return await server.call(tool, args)

    return run


def _schema(schema: Any) -> dict[str, Any]:
    # Tool schemas don't need the "$schema" draft marker that zod-based servers add.
    schema = {k: v for k, v in dict(schema or {}).items() if k != "$schema"}
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return schema


def _label(server: str, tool: str) -> str:
    if "browser" in tool or server in ("playwright", "browser"):
        return "Using the browser"
    return f"Using {server}"
