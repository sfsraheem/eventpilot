"""Spec for rollback() ([YOU WRITE]) plus integration tests against the real MCP
server in rollback mode and the Event API on the test DB."""

import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from agent.rollback import RollbackTarget, logged, rollback, rollback_targets
from agent.tools import ToolOutcome, make_tool_caller
from app.models import AgentAction
from mcp_server.client import EventApiClient
from mcp_server.server import build_server
from observability.run_logger import RunLogger

pytestmark = pytest.mark.anyio


def T(seq: int, kind: str) -> RollbackTarget:
    return RollbackTarget(seq, kind, f"{kind}-{seq}")


class FakeDeletes:
    """Records delete calls. `errors` maps target id -> error envelope; `raises` -> exception."""

    def __init__(self, errors: dict[str, dict] | None = None, raises: set[str] | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.errors, self.raises = errors or {}, raises or set()

    async def __call__(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        self.calls.append((name, args))
        target_id = next(iter(args.values()))
        if target_id in self.raises:
            raise RuntimeError("connection reset")
        if target_id in self.errors:
            return ToolOutcome(ok=False, error=self.errors[target_id])
        return ToolOutcome(ok=True, data={"deleted": target_id})


# ---------------------------------------------------------------- [YOU WRITE] spec
async def test_deletes_newest_first_with_the_right_tool() -> None:
    calls = FakeDeletes()
    shuffled = [T(1, "event"), T(4, "session"), T(2, "speaker"), T(3, "booth")]
    report = await rollback(shuffled, calls)
    assert calls.calls == [
        ("delete_session", {"session_id": "session-4"}),
        ("delete_booth", {"booth_id": "booth-3"}),
        ("delete_speaker", {"speaker_id": "speaker-2"}),
        ("delete_event", {"event_id": "event-1"}),
    ]
    assert [t.seq for t in report.deleted] == [4, 3, 2, 1]
    assert report.complete


async def test_404_means_already_gone() -> None:
    calls = FakeDeletes(errors={"booth-3": {"error": "not_found", "detail": "Booth not found", "status": 404}})
    report = await rollback([T(3, "booth"), T(1, "event")], calls)
    assert report.already_gone == [T(3, "booth")]
    assert report.deleted == [T(1, "event")]
    assert report.complete  # nothing of ours is left behind


async def test_409_keeps_the_object_and_says_why() -> None:
    detail = "Event event-1 still has 1 sessions; delete those first"
    calls = FakeDeletes(errors={"event-1": {"error": "event_has_children", "detail": detail, "status": 409}})
    report = await rollback([T(2, "session"), T(1, "event")], calls)
    assert report.deleted == [T(2, "session")]
    assert len(report.kept) == 1 and report.kept[0][0] == T(1, "event")
    assert "still has 1 sessions" in report.kept[0][1]
    assert not report.complete


async def test_other_errors_are_recorded_and_the_rest_continue() -> None:
    calls = FakeDeletes(errors={"session-3": {"error": "http_error", "detail": "boom", "status": 500}})
    report = await rollback([T(3, "session"), T(2, "booth"), T(1, "event")], calls)
    assert [t for t, _ in report.failed] == [T(3, "session")]
    assert "http_error" in report.failed[0][1]
    assert report.deleted == [T(2, "booth"), T(1, "event")]


async def test_an_exception_never_stops_the_rollback() -> None:
    calls = FakeDeletes(raises={"booth-2"})
    report = await rollback([T(3, "session"), T(2, "booth"), T(1, "event")], calls)  # must not raise
    assert [t for t, _ in report.failed] == [T(2, "booth")]
    assert "connection reset" in report.failed[0][1]
    assert report.deleted == [T(3, "session"), T(1, "event")]


async def test_unknown_target_type_is_a_failure() -> None:
    calls = FakeDeletes()
    report = await rollback([T(2, "document"), T(1, "event")], calls)
    assert [t for t, _ in report.failed] == [T(2, "document")]
    assert calls.calls == [("delete_event", {"event_id": "event-1"})]


async def test_empty_rollback() -> None:
    report = await rollback([], FakeDeletes())
    assert report.complete and report.deleted == []


# ---------------------------------------------------------------- integration (provided parts + yours)
async def _run_creates(session, logger: RunLogger, run_id: str) -> dict[str, str]:
    """Create an event, speaker, session and booth, logged like a real run."""
    call = make_tool_caller(session)
    made: dict[str, str] = {}
    steps = [
        ("event", "create_event", lambda m: {"name": "X", "start_date": "2027-03-10", "end_date": "2027-03-10"}),
        ("speaker", "add_speaker", lambda m: {"event_id": m["event"], "full_name": "Ali"}),
        ("session", "add_session", lambda m: {"event_id": m["event"], "title": "K", "room": "A", "speaker_id": m["speaker"],
                                              "starts_at": "2027-03-10T10:00:00", "ends_at": "2027-03-10T11:00:00"}),
        ("booth", "create_booth", lambda m: {"event_id": m["event"], "sponsor_name": "Acme", "tier": "gold", "booth_number": "1"}),
    ]
    for i, (kind, tool, build) in enumerate(steps):
        args = build(made)
        out = await call(tool, args)
        assert out.ok, out.error
        logger.log_action(run_id, i, tool, args, True, out.data)
        made[kind] = out.data["id"]
    return made


async def test_rollback_targets_is_the_agreed_query(session_factory: sessionmaker) -> None:
    logger = RunLogger(session_factory)
    run_id = logger.start_run("t", "r")
    logger.log_action(run_id, 0, "create_event", {}, True, {"id": str(uuid.uuid4())})
    logger.log_action(run_id, 1, "get_event", {}, True, {"id": str(uuid.uuid4())})      # read: no target
    logger.log_action(run_id, 2, "add_session", {}, False, {"error": "session_overlap"})  # failed: no target
    logger.log_action(run_id, 3, "create_booth", {}, True, {"id": str(uuid.uuid4())})
    assert [(t.seq, t.target_type) for t in rollback_targets(session_factory, run_id)] == [(4, "booth"), (1, "event")]


async def test_full_rollback_through_mcp(api_app: FastAPI, session_factory: sessionmaker) -> None:
    logger = RunLogger(session_factory)
    run_id = logger.start_run("t", "r")
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=api_app), base_url="http://test")
    api = EventApiClient(http=http)
    async with create_connected_server_and_client_session(build_server("agent", api=api)) as s:
        made = await _run_creates(s, logger, run_id)
    async with create_connected_server_and_client_session(build_server("rollback", api=api)) as s:
        report = await rollback(rollback_targets(session_factory, run_id), logged(make_tool_caller(s), logger, run_id))
        gone = await make_tool_caller(s)("get_event", {"event_id": made["event"]})
    await http.aclose()

    assert report.complete and len(report.deleted) == 4
    assert gone.error["status"] == 404
    with session_factory() as db:  # every delete is in the audit log too
        deletes = db.scalars(select(AgentAction.tool_name).where(
            AgentAction.run_id == uuid.UUID(run_id), AgentAction.step_index == -1).order_by(AgentAction.seq)).all()
    assert deletes == ["delete_booth", "delete_session", "delete_speaker", "delete_event"]


async def test_hand_added_session_keeps_the_event(api_app: FastAPI, session_factory: sessionmaker) -> None:
    logger = RunLogger(session_factory)
    run_id = logger.start_run("t", "r")
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=api_app), base_url="http://test")
    api = EventApiClient(http=http)
    async with create_connected_server_and_client_session(build_server("agent", api=api)) as s:
        made = await _run_creates(s, logger, run_id)
    # A person adds a session to the run's event after the run (not in agent_actions).
    hand = await api.add_session(made["event"], {"title": "Hand-added", "room": "B",
                                                 "starts_at": "2027-03-10T12:00:00", "ends_at": "2027-03-10T13:00:00"})
    async with create_connected_server_and_client_session(build_server("rollback", api=api)) as s:
        report = await rollback(rollback_targets(session_factory, run_id), make_tool_caller(s))
    sessions = await api.list_sessions(made["event"])
    await http.aclose()

    assert [t.target_type for t in report.deleted] == ["booth", "session", "speaker"]
    assert [t.target_type for t, _ in report.kept] == ["event"] and "still has 1 sessions" in report.kept[0][1]
    assert [s["id"] for s in sessions] == [hand["id"]]  # the person's session survived
