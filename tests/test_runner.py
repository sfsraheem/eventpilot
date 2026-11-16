"""Agent service: HTTP + WebSocket flow with a scripted LLM and fake tools (no network)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent.checkpoint import memory_checkpointer
from agent.events import to_events
from agent.graph import build_graph
from agent.runner import RunManager, create_app
from agent.state import Failure, Step
from tests.test_agent_graph import (DOWN, EVENT, KEYNOTE, LIMITS, MODEL, OVERLAP, PANEL_A, PANEL_B, TOOLS,
                                    FakeLLM, FakeTools)


def make_app(llm: FakeLLM, tools: FakeTools, checkpointer: Any = None):
    graph = build_graph(llm, TOOLS, "s", tools, checkpointer or memory_checkpointer(), LIMITS, MODEL)  # type: ignore[arg-type]

    @asynccontextmanager
    async def manager() -> AsyncIterator[RunManager]:
        m = RunManager(graph, LIMITS)
        try:
            yield m
        finally:
            await m.shutdown()

    return create_app(manager)


def read_until(ws: Any, *types: str, limit: int = 80) -> list[dict]:
    events = []
    for _ in range(limit):
        events.append(ws.receive_json())
        if events[-1]["type"] in types:
            return events
    raise AssertionError(f"none of {types} within {limit} events: {[e['type'] for e in events]}")


def kinds(events: list[dict]) -> list[str]:
    return [e["type"] for e in events]


# ---------------------------------------------------------------- full flow
def test_start_stream_approve_complete() -> None:
    tools = FakeTools(docs=[{"filename": "brief.md", "chunk_index": 0, "content": "x"}])
    with TestClient(make_app(FakeLLM([EVENT, KEYNOTE]), tools)) as client:
        started = client.post("/agent/runs", json={"request": "set it up"})
        assert started.status_code == 202
        tid = started.json()["thread_id"]
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:
            first = read_until(ws, "awaiting_approval")
            assert tools.calls == []  # nothing written while waiting
            assert client.get(f"/agent/runs/{tid}").json()["status"] == "awaiting_approval"
            assert client.post(f"/agent/runs/{tid}/approve").status_code == 202
            rest = read_until(ws, "completed")

    assert kinds(first) == ["node_started", "retrieved", "node_started", "plan_ready", "node_started", "awaiting_approval"]
    assert first[0]["data"] == {"node": "retrieve"} and first[1]["data"]["chunks"] == 1
    assert first[-1]["data"]["kind"] == "plan" and [s["tool"] for s in first[-1]["data"]["steps"]] == ["create_event", "add_session"]
    calls = [e for e in rest if e["type"] == "tool_called"]
    results = [e for e in rest if e["type"] == "step_result"]
    assert [c["data"]["tool"] for c in calls] == ["create_event", "add_session"]
    assert calls[1]["data"]["args"]["event_id"] == results[0]["data"]["id"]  # resolved placeholder
    assert all(r["data"]["status"] == "done" for r in results)
    assert "Outcome: completed" in rest[-1]["data"]["summary"]
    seqs = [e["seq"] for e in first + rest]
    assert seqs == list(range(1, len(seqs) + 1)) and all(e["thread_id"] == tid for e in first + rest)


def test_reject_ends_the_run_without_writes() -> None:
    tools = FakeTools()
    with TestClient(make_app(FakeLLM([EVENT]), tools)) as client:
        tid = client.post("/agent/runs", json={"request": "x"}).json()["thread_id"]
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:
            read_until(ws, "awaiting_approval")
            client.post(f"/agent/runs/{tid}/reject", json={"reason": "wrong city"})
            end = read_until(ws, "failed", "completed")[-1]
    assert end["type"] == "failed" and end["data"]["outcome"] == "rejected"
    assert "wrong city" in end["data"]["summary"] and tools.calls == []


def test_retry_and_replan_show_up_in_the_stream() -> None:
    tools = FakeTools(({"title": "Keynote"}, [DOWN]), ({"title": "Panel", "room": "Room A"}, [OVERLAP]))
    with TestClient(make_app(FakeLLM([EVENT, KEYNOTE, PANEL_A], [PANEL_B]), tools)) as client:
        tid = client.post("/agent/runs", json={"request": "x"}).json()["thread_id"]
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:
            read_until(ws, "awaiting_approval")
            client.post(f"/agent/runs/{tid}/approve")
            middle = read_until(ws, "awaiting_approval")
            client.post(f"/agent/runs/{tid}/approve")
            read_until(ws, "completed")
    retry = next(e for e in middle if e["type"] == "retrying")
    assert retry["data"]["code"] == "api_unreachable" and retry["data"]["step_index"] == 1
    failed = [e for e in middle if e["type"] == "step_result" and e["data"]["status"] == "failed"]
    assert [f["data"]["code"] for f in failed] == ["api_unreachable", "session_overlap"]
    assert next(e for e in middle if e["type"] == "replanning")["data"]["code"] == "session_overlap"
    assert middle[-1]["data"]["kind"] == "replan"
    assert middle[-1]["data"]["diff"] == ['~ [2] add_session: room: "Room A" -> "Room B"']


# ---------------------------------------------------------------- errors, replay
def test_error_codes() -> None:
    with TestClient(make_app(FakeLLM([EVENT]), FakeTools())) as client:
        assert client.get("/agent/runs/nope").status_code == 404
        assert client.post("/agent/runs/nope/approve").json()["error"] == "not_found"
        assert client.post("/agent/runs", json={"request": ""}).status_code == 422
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/agent/runs/nope/stream") as ws:
                ws.receive_json()
        assert closed.value.code == 4404

        tid = client.post("/agent/runs", json={"request": "x"}).json()["thread_id"]
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:
            read_until(ws, "awaiting_approval")
            assert client.post(f"/agent/runs/{tid}/approve").status_code == 202
            second = client.post(f"/agent/runs/{tid}/approve")  # a double click
            # Refused either way: still working on the first approval, or already past it.
            assert second.status_code == 409 and second.json()["error"] in ("run_busy", "not_awaiting_approval")
            read_until(ws, "completed")
        assert client.post(f"/agent/runs/{tid}/resume").status_code == 409


def test_late_subscriber_gets_the_whole_history() -> None:
    with TestClient(make_app(FakeLLM([EVENT]), FakeTools())) as client:
        tid = client.post("/agent/runs", json={"request": "x"}).json()["thread_id"]
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:
            read_until(ws, "awaiting_approval")
            client.post(f"/agent/runs/{tid}/approve")
            live = read_until(ws, "completed")
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:  # connects after the end
            replay = read_until(ws, "completed")
    assert replay[0]["seq"] == 1 and replay[-1] == live[-1]


# ---------------------------------------------------------------- restart
def test_run_waiting_for_approval_survives_a_service_restart() -> None:
    checkpointer = memory_checkpointer()  # shared, like Postgres across restarts
    tools = FakeTools()
    with TestClient(make_app(FakeLLM([EVENT, KEYNOTE]), tools, checkpointer)) as client:
        tid = client.post("/agent/runs", json={"request": "x"}).json()["thread_id"]
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:
            read_until(ws, "awaiting_approval")
    # ...service stops; a new process starts with empty memory...
    with TestClient(make_app(FakeLLM(), tools, checkpointer)) as client:
        assert client.get(f"/agent/runs/{tid}").json()["status"] == "awaiting_approval"
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:
            snapshot = ws.receive_json()
            assert snapshot["type"] == "snapshot" and snapshot["seq"] == 1
            assert snapshot["data"]["status"] == "awaiting_approval"
            assert [s["tool"] for s in snapshot["data"]["approval"]["steps"]] == ["create_event", "add_session"]
            client.post(f"/agent/runs/{tid}/approve")
            assert read_until(ws, "completed")[-1]["type"] == "completed"
    assert [c[0] for c in tools.calls] == ["create_event", "add_session"]


# ---------------------------------------------------------------- page
def test_index_page_never_renders_server_text_as_html() -> None:
    with TestClient(make_app(FakeLLM(), FakeTools())) as client:
        page = client.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    for sink in (".innerHTML", ".outerHTML", ".insertAdjacentHTML", "document.write"):  # HTML-parsing sinks
        assert sink not in page.text, sink
    assert ".textContent" in page.text and "Approve" in page.text


# ---------------------------------------------------------------- event mapping
def test_to_events_mapping() -> None:
    step = Step(index=0, tool="create_event", args={}, status="done", result={"id": "e1"})
    assert to_events("tasks", {"name": "planner", "triggers": ("x",)}) == [{"type": "node_started", "data": {"node": "planner"}}]
    assert to_events("tasks", {"name": "planner", "result": {}}) == []                  # finish events dropped
    assert to_events("custom", {"type": "something_else"}) == []                       # unknown custom events dropped
    done = to_events("updates", {"validator": {"plan": [step], "current_step": 1, "failure": None}})
    assert done == [{"type": "step_result", "data": {"step_index": 0, "tool": "create_event", "status": "done", "id": "e1"}}]
    fail = Failure(step_index=0, tool="create_event", kind="rule", code="invalid_date_range", status=422, detail="d" * 900)
    failed = to_events("updates", {"validator": {"plan": [step], "failure": fail}})[0]["data"]
    assert failed["code"] == "invalid_date_range" and len(failed["detail"]) == 300
    assert to_events("updates", {"recovery": {"decision": "give_up", "failures": [fail.model_dump()], "plan": [step]}}) == []
    assert to_events("updates", {"summarizer": {"outcome": "aborted", "summary": "s"}})[0]["type"] == "failed"


# ---------------------------------------------------------------- race: approve the instant the event arrives
class SlowTail:
    """Wraps a graph so each stream segment keeps running a moment after its last chunk,
    the way LangGraph does after an interrupt (final task events, checkpoint write)."""

    def __init__(self, graph: Any) -> None:
        self._graph = graph

    async def astream(self, *args: Any, **kwargs: Any):
        async for item in self._graph.astream(*args, **kwargs):
            yield item
        await asyncio.sleep(0.3)

    async def aget_state(self, *args: Any, **kwargs: Any) -> Any:
        return await self._graph.aget_state(*args, **kwargs)


@pytest.mark.anyio
async def test_approve_sent_the_instant_awaiting_approval_arrives() -> None:
    graph = SlowTail(build_graph(FakeLLM([EVENT]), TOOLS, "s", FakeTools(), memory_checkpointer(), LIMITS, MODEL))  # type: ignore[arg-type]
    manager = RunManager(graph, LIMITS)
    tid = (await manager.start("x"))["thread_id"]
    queue = manager.hub(tid).subscribe()
    while (await queue.get())["type"] != "awaiting_approval":
        pass
    # Terminal events are published last, so by the time one arrives the segment is done
    # (even though this graph keeps working 0.3 s after its last chunk)...
    assert not manager.busy(tid)
    await manager.decide(tid, {"action": "approve"})  # ...and an instant approval works
    while (event := await queue.get())["type"] not in ("completed", "failed"):
        pass
    assert not manager.busy(tid)
    assert (await manager.snapshot(tid))["status"] == "completed"  # GET right away is accurate too
    await manager.shutdown()
    assert event["type"] == "completed"
