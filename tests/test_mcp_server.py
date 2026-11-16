"""Integration tests: real MCP protocol calls -> MCP server -> Event API -> test DB.

The MCP client and server talk over in-memory streams, and the server's HTTP client
is routed straight into the FastAPI app (ASGITransport), so no ports are needed.
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, TextResourceContents

from mcp_server.client import EventApiClient, EventApiError
from mcp_server.server import Mode, build_server

pytestmark = pytest.mark.anyio

READ = {"get_event", "list_events", "list_sessions", "list_speakers", "list_booths", "search_documents"}
WRITE = {"create_event", "add_speaker", "add_session", "create_booth"}
DELETE = {"delete_session", "delete_booth", "delete_speaker", "delete_event"}

EVENT_ARGS = {
    "name": "DevSummit",
    "start_date": "2027-03-10",
    "end_date": "2027-03-11",
    "timezone": "Asia/Dubai",
}


@asynccontextmanager
async def connect(app: FastAPI, mode: Mode = "agent") -> AsyncIterator[ClientSession]:
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    server = build_server(mode, api=EventApiClient(http=http))
    async with create_connected_server_and_client_session(server) as session:
        yield session
    await http.aclose()


def ok(result: CallToolResult) -> dict:
    assert not result.isError, result.content
    assert result.structuredContent is not None
    return result.structuredContent


def error(result: CallToolResult) -> dict:
    assert result.isError
    return json.loads(result.content[0].text)


# ---------------- permissions ----------------
@pytest.mark.parametrize(
    ("mode", "expected"),
    [("readonly", READ), ("agent", READ | WRITE), ("rollback", READ | DELETE)],
)
async def test_mode_controls_which_tools_exist(api_app: FastAPI, mode: Mode, expected: set) -> None:
    async with connect(api_app, mode) as s:
        names = {t.name for t in (await s.list_tools()).tools}
    assert names == expected


async def test_tool_annotations_mark_reads_and_deletes(api_app: FastAPI) -> None:
    async with connect(api_app, "rollback") as s:
        tools = {t.name: t.annotations for t in (await s.list_tools()).tools}
    assert tools["get_event"].readOnlyHint is True
    assert tools["delete_session"].destructiveHint is True


async def test_agent_mode_cannot_call_delete(api_app: FastAPI) -> None:
    async with connect(api_app, "agent") as s:
        r = await s.call_tool("delete_session", {"session_id": "00000000-0000-0000-0000-000000000000"})
    assert r.isError
    assert "Unknown tool" in r.content[0].text


def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        build_server("admin")  # type: ignore[arg-type]


# ---------------- resource ----------------
async def test_schema_resource(api_app: FastAPI) -> None:
    async with connect(api_app) as s:
        uris = [str(r.uri) for r in (await s.list_resources()).resources]
        res = await s.read_resource("event://schema")
    assert uris == ["event://schema"]
    content = res.contents[0]
    assert isinstance(content, TextResourceContents)
    assert "session_overlap" in content.text and "duplicate_booth_number" in content.text


# ---------------- happy path ----------------
async def test_build_an_event_through_mcp(api_app: FastAPI) -> None:
    async with connect(api_app) as s:
        event = ok(await s.call_tool("create_event", EVENT_ARGS))
        eid = event["id"]
        speaker = ok(await s.call_tool("add_speaker", {"event_id": eid, "full_name": "Ali Khan"}))
        ok(await s.call_tool("add_session", {
            "event_id": eid, "title": "Keynote", "room": "Room A",
            "starts_at": "2027-03-10T10:00:00", "ends_at": "2027-03-10T11:00:00",
            "speaker_id": speaker["id"],
        }))
        ok(await s.call_tool("create_booth", {
            "event_id": eid, "sponsor_name": "Acme", "tier": "gold", "booth_number": "A1",
        }))

        detail = ok(await s.call_tool("get_event", {"event_id": eid}))
        sessions = ok(await s.call_tool("list_sessions", {"event_id": eid}))["items"]

    assert (detail["speaker_count"], detail["session_count"], detail["booth_count"]) == (1, 1, 1)
    assert sessions[0]["speaker_id"] == speaker["id"]


# ---------------- errors reach the agent intact ----------------
async def test_rule_violation_returns_structured_error(api_app: FastAPI) -> None:
    session = {"title": "Keynote", "room": "Room A",
               "starts_at": "2027-03-10T10:00:00", "ends_at": "2027-03-10T11:00:00"}
    async with connect(api_app) as s:
        eid = ok(await s.call_tool("create_event", EVENT_ARGS))["id"]
        ok(await s.call_tool("add_session", {"event_id": eid, **session}))
        err = error(await s.call_tool("add_session", {"event_id": eid, **session, "title": "Panel"}))
    assert err["error"] == "session_overlap"
    assert err["status"] == 422
    assert "Keynote" in err["detail"]


async def test_not_found_is_structured(api_app: FastAPI) -> None:
    async with connect(api_app) as s:
        err = error(await s.call_tool("get_event", {"event_id": "00000000-0000-0000-0000-000000000000"}))
    assert (err["error"], err["status"]) == ("not_found", 404)


async def test_bad_arguments_are_rejected_before_calling_the_api(api_app: FastAPI) -> None:
    async with connect(api_app) as s:
        eid = ok(await s.call_tool("create_event", EVENT_ARGS))["id"]
        r = await s.call_tool("create_booth", {
            "event_id": eid, "sponsor_name": "Acme", "tier": "platinum", "booth_number": "A1",
        })
        booths = ok(await s.call_tool("list_booths", {"event_id": eid}))["items"]
    assert r.isError and "tier" in r.content[0].text
    assert booths == []


# ---------------- rollback mode ----------------
async def test_rollback_mode_can_delete(api_app: FastAPI) -> None:
    async with connect(api_app, "agent") as s:
        eid = ok(await s.call_tool("create_event", EVENT_ARGS))["id"]
        booth = ok(await s.call_tool("create_booth", {
            "event_id": eid, "sponsor_name": "Acme", "tier": "gold", "booth_number": "A1",
        }))
    async with connect(api_app, "rollback") as s:
        assert ok(await s.call_tool("delete_booth", {"booth_id": booth["id"]})) == {"deleted": booth["id"]}
        assert ok(await s.call_tool("list_booths", {"event_id": eid}))["items"] == []


# ---------------- client: transport failures ----------------
async def test_unreachable_api_is_reported_as_transient() -> None:
    api = EventApiClient(base_url="http://127.0.0.1:1")  # nothing listens on port 1
    with pytest.raises(EventApiError) as exc:
        await api.get_event("00000000-0000-0000-0000-000000000000")
    assert (exc.value.error, exc.value.status) == ("api_unreachable", 503)



async def test_rollback_mode_delete_order_and_409(api_app: FastAPI) -> None:
    async with connect(api_app, "agent") as s:
        eid = ok(await s.call_tool("create_event", EVENT_ARGS))["id"]
        spk = ok(await s.call_tool("add_speaker", {"event_id": eid, "full_name": "Ali"}))["id"]
        ses = ok(await s.call_tool("add_session", {
            "event_id": eid, "title": "Keynote", "room": "A", "speaker_id": spk,
            "starts_at": "2027-03-10T10:00:00", "ends_at": "2027-03-10T11:00:00"}))["id"]
    async with connect(api_app, "rollback") as s:
        # Parents first: refused while children exist.
        assert error(await s.call_tool("delete_event", {"event_id": eid}))["error"] == "event_has_children"
        assert error(await s.call_tool("delete_speaker", {"speaker_id": spk}))["status"] == 409
        # Children first (reverse creation order) works.
        ok(await s.call_tool("delete_session", {"session_id": ses}))
        ok(await s.call_tool("delete_speaker", {"speaker_id": spk}))
        ok(await s.call_tool("delete_event", {"event_id": eid}))
        assert error(await s.call_tool("get_event", {"event_id": eid}))["status"] == 404


async def test_search_documents_tool(api_app: FastAPI) -> None:
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=api_app), base_url="http://test")
    await http.post("/documents", files={"file": ("brief.md", open("samples/devsummit_brief.md", "rb").read())})
    async with create_connected_server_and_client_session(build_server("readonly", api=EventApiClient(http=http))) as s:
        hits = ok(await s.call_tool("search_documents", {"query": "LLM evaluation regression testing", "k": 2}))["items"]
        bad = await s.call_tool("search_documents", {"query": "x", "k": 99})
    await http.aclose()
    assert len(hits) == 2 and "### Priya Raman" in hits[0]["content"]
    assert bad.isError  # k is limited to 1..20 by the tool schema


@pytest.mark.parametrize(("exc", "code"), [
    (httpx.ConnectError("refused"), "api_unreachable"),          # never sent
    (httpx.ConnectTimeout("slow connect"), "api_unreachable"),   # never sent
    (httpx.ReadTimeout("slow response"), "api_response_lost"),   # sent; may have been written
    (httpx.RemoteProtocolError("server disconnected"), "api_response_lost"),
])
async def test_client_tells_not_sent_from_maybe_written(exc: Exception, code: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc
    api = EventApiClient(http=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test"))
    with pytest.raises(EventApiError) as err:
        await api.create_booth("e1", {"sponsor_name": "A", "tier": "gold", "booth_number": "A1"})
    assert (err.value.error, err.value.status) == (code, 503)
