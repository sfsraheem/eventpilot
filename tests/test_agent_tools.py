"""The agent's MCP bridge against the real MCP server (in-memory) + test DB."""

import httpx
import pytest
from fastapi import FastAPI
from mcp.shared.memory import create_connected_server_and_client_session

from agent.tools import load_schema_doc, load_tool_specs, make_tool_caller
from mcp_server.client import EventApiClient
from mcp_server.server import build_server

pytestmark = pytest.mark.anyio

EVENT = {"name": "X", "start_date": "2027-03-10", "end_date": "2027-03-10", "timezone": "UTC"}


async def test_bridge_parses_success_and_errors(api_app: FastAPI) -> None:
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=api_app), base_url="http://test")
    server = build_server("agent", api=EventApiClient(http=http))
    async with create_connected_server_and_client_session(server) as session:
        tools = await load_tool_specs(session)
        schema = await load_schema_doc(session)
        call = make_tool_caller(session)

        created = await call("create_event", EVENT)
        missing = await call("get_event", {"event_id": "00000000-0000-0000-0000-000000000000"})
        bad_args = await call("create_booth", {"event_id": created.data["id"], "sponsor_name": "A", "tier": "platinum", "booth_number": "1"})
        not_allowed = await call("delete_session", {"session_id": "00000000-0000-0000-0000-000000000000"})
    await http.aclose()

    assert {t.name for t in tools} >= {"create_event", "add_session"}
    assert "delete_session" not in {t.name for t in tools}
    assert "session_overlap" in schema
    assert created.ok and "id" in created.data
    assert (missing.ok, missing.error["error"], missing.error["status"]) == (False, "not_found", 404)
    assert bad_args.error["error"] == "invalid_tool_call" and "tier" in bad_args.error["detail"]
    assert not_allowed.error["error"] == "invalid_tool_call"
