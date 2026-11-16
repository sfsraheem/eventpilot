"""Bridge between the agent and the MCP server.

The executor calls MCP tools through a plain `ClientSession`, not LangChain tool
wrappers, so it can read `isError` and the JSON error envelope
({"error", "detail", "status"}) exactly as the server sends them.
"""

import json
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient
from mcp import ClientSession
from mcp.types import CallToolResult, TextResourceContents

SERVER_NAME = "eventpilot"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    data: dict[str, Any] | None = None   # structured result on success
    error: dict[str, Any] | None = None  # {"error", "detail", "status"} on failure


ToolCaller = Callable[[str, dict[str, Any]], Awaitable[ToolOutcome]]


@asynccontextmanager
async def mcp_session(mode: str = "agent", event_api_url: str = "http://localhost:8000") -> AsyncIterator[ClientSession]:
    """Start the MCP server as a stdio subprocess and open a session to it.

    The *launcher* chooses MCP_MODE. The agent always runs in "agent" mode, so delete
    tools don't exist in its session.
    """
    client = MultiServerMCPClient({
        SERVER_NAME: {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "mcp_server.server"],
            "env": {
                "MCP_MODE": mode,
                "EVENT_API_URL": event_api_url,
                "PATH": os.environ.get("PATH", ""),
            },
        }
    })
    async with client.session(SERVER_NAME) as session:
        yield session


async def load_tool_specs(session: ClientSession) -> list[ToolSpec]:
    tools = (await session.list_tools()).tools
    return [ToolSpec(t.name, t.description or "", t.inputSchema) for t in tools]


async def load_schema_doc(session: ClientSession) -> str:
    res = await session.read_resource("event://schema")  # type: ignore[arg-type]
    return "\n".join(c.text for c in res.contents if isinstance(c, TextResourceContents))


def parse_result(result: CallToolResult) -> ToolOutcome:
    text = "".join(getattr(c, "text", "") for c in result.content)
    if not result.isError:
        return ToolOutcome(ok=True, data=result.structuredContent or {})
    try:
        envelope = json.loads(text)
        if isinstance(envelope, dict) and "error" in envelope:
            return ToolOutcome(ok=False, error=envelope)
    except json.JSONDecodeError:
        pass
    # Non-JSON errors come from argument validation (before the API is called) or
    # from calling a tool that isn't registered.
    return ToolOutcome(ok=False, error={"error": "invalid_tool_call", "detail": text, "status": 400})


def make_tool_caller(session: ClientSession) -> ToolCaller:
    async def call(name: str, args: dict[str, Any]) -> ToolOutcome:
        return parse_result(await session.call_tool(name, args))

    return call
