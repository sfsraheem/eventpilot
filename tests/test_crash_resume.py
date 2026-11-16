"""Crash safety with the real Postgres checkpointer.

A "crash" is an exception escaping a tool call, which kills graph.ainvoke the way a
dead process would. Each resume uses a NEW graph and a NEW checkpointer connection,
like a restarted process; only Postgres carries state across.
"""

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from agent.checkpoint import postgres_checkpointer
from agent.graph import build_graph, run_config
from agent.tools import ToolOutcome
from app.config import get_settings
from app.models import AgentAction
from observability.run_logger import RunLogger
from tests.test_agent_graph import EVENT, LIMITS, MODEL, TOOLS, FakeLLM, S

pytestmark = pytest.mark.anyio
DB_URL = get_settings().test_database_url
LIST_TOOLS = ["get_event", "list_events", "list_sessions", "list_speakers", "list_booths"]
BOOTH = S(1, "create_booth", [0], event_id="$step0.id", sponsor_name="Acme", tier="gold", booth_number="A1")
SESSION = S(2, "add_session", [0], event_id="$step0.id", title="Keynote", room="Room A",
            starts_at="2027-03-10T10:00:00", ends_at="2027-03-10T11:00:00")


class Crash(Exception):
    """Stands in for the process dying mid-call."""


class StoreTools:
    """A tiny fake Event API with an in-memory store, so reconciliation can read it.
    `crash` = (tool, "after"|"before"): die once on that tool, after or before writing."""

    KIND = {"create_event": "events", "add_speaker": "speakers", "add_session": "sessions", "create_booth": "booths"}

    def __init__(self, crash: tuple[str, str] | None = None) -> None:
        self.store: dict[str, list[dict]] = {k: [] for k in ("events", "speakers", "sessions", "booths")}
        self.calls: list[str] = []
        self.crash = crash

    async def __call__(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        if name == "search_documents":  # retrieval: not a plan step, no documents here
            return ToolOutcome(ok=True, data={"items": []})
        self.calls.append(name)
        if self.crash == (name, "before"):
            self.crash = None
            raise Crash(name)
        if name in self.KIND:
            obj = {"id": str(uuid.uuid4()), **args}
            if name == "create_event":
                obj |= {"timezone": "UTC", "created_at": datetime.now(timezone.utc).isoformat()}
            self.store[self.KIND[name]].append(obj)
            if self.crash == (name, "after"):
                self.crash = None
                raise Crash(name)  # the write happened, but we never hear back
            return ToolOutcome(ok=True, data=obj)
        if name == "list_events":
            return ToolOutcome(ok=True, data={"items": self.store["events"]})
        if name == "get_event":
            return ToolOutcome(ok=True, data=next(e for e in self.store["events"] if e["id"] == args["event_id"]))
        kind = name.removeprefix("list_")
        return ToolOutcome(ok=True, data={"items": [o for o in self.store[kind] if o.get("event_id") == args["event_id"]]})

    def count(self, kind: str) -> int:
        return len(self.store[kind])




async def run_until_crash(plan_steps: list, tools: StoreTools, logger: RunLogger, policy: str = "auto") -> tuple[str, str]:
    thread_id = str(uuid.uuid4())
    run_id = logger.start_run(thread_id, "r", approval_policy=policy)
    async with postgres_checkpointer(DB_URL) as cp:
        graph = build_graph(FakeLLM(plan_steps), TOOLS, "s", tools, cp, LIMITS, MODEL, logger)  # type: ignore[arg-type]
        with pytest.raises(Crash):
            await graph.ainvoke({"request": "r", "run_id": run_id, "approval_policy": policy},
                                run_config(thread_id, LIMITS))
    return thread_id, run_id


async def resume(thread_id: str, tools: StoreTools, logger: RunLogger) -> dict:
    """A fresh process: new checkpointer connection, new graph, same thread."""
    async with postgres_checkpointer(DB_URL) as cp:
        graph = build_graph(FakeLLM(), TOOLS, "s", tools, cp, LIMITS, MODEL, logger)  # type: ignore[arg-type]
        config = run_config(thread_id, LIMITS)
        await graph.ainvoke(None, config)  # None = continue from the last checkpoint
        return (await graph.aget_state(config)).values


def actions(session_factory: sessionmaker, run_id: str) -> list[tuple[int, str, str, str | None]]:
    """Plan-step rows only (step_index >= 0), oldest first."""
    with session_factory() as db:
        rows = db.scalars(select(AgentAction).where(AgentAction.run_id == uuid.UUID(run_id),
                                                    AgentAction.step_index >= 0)
                          .order_by(AgentAction.seq)).all()
        return [(r.step_index, r.tool_name, r.status, r.error_message) for r in rows]


async def test_crash_after_a_write_is_reconciled_not_repeated(session_factory: sessionmaker) -> None:
    logger = RunLogger(session_factory)
    tools = StoreTools(crash=("create_booth", "after"))
    thread_id, run_id = await run_until_crash([EVENT, BOOTH, SESSION], tools, logger)
    assert tools.count("booths") == 1
    assert actions(session_factory, run_id)[-1][:3] == (1, "create_booth", "pending")  # crash left it pending

    state = await resume(thread_id, tools, logger)

    assert state["outcome"] == "completed"
    assert tools.count("booths") == 1                       # no duplicate
    assert tools.calls.count("create_booth") == 1           # never called again
    assert state["plan"][1].result["id"] == tools.store["booths"][0]["id"]
    rows = actions(session_factory, run_id)
    assert rows[1][:3] == (1, "create_booth", "ok") and "reconciled" in rows[1][3]


async def test_crash_before_the_write_calls_again(session_factory: sessionmaker) -> None:
    logger = RunLogger(session_factory)
    tools = StoreTools(crash=("create_booth", "before"))
    thread_id, run_id = await run_until_crash([EVENT, BOOTH], tools, logger)
    assert tools.count("booths") == 0

    state = await resume(thread_id, tools, logger)

    assert state["outcome"] == "completed" and tools.count("booths") == 1
    rows = actions(session_factory, run_id)
    assert [r[:3] for r in rows] == [(0, "create_event", "ok"), (1, "create_booth", "error"), (1, "create_booth", "ok")]
    assert "nothing was created" in rows[1][3]


async def test_crash_during_create_event_ignores_older_events_with_the_same_name(session_factory: sessionmaker) -> None:
    logger = RunLogger(session_factory)
    tools = StoreTools(crash=("create_event", "after"))
    older = {"id": str(uuid.uuid4()), **EVENT.args, "timezone": "UTC", "created_at": "2020-01-01T00:00:00+00:00"}
    tools.store["events"].append(older)
    thread_id, run_id = await run_until_crash([EVENT, BOOTH], tools, logger)

    state = await resume(thread_id, tools, logger)

    assert state["outcome"] == "completed" and tools.count("events") == 2  # the old one + ours, no third
    ours = state["plan"][0].result["id"]
    assert ours != older["id"]
    assert tools.store["booths"][0]["event_id"] == ours     # the booth went on OUR event


async def test_crash_while_waiting_for_approval_resumes_the_same_plan(session_factory: sessionmaker) -> None:
    """The live 'kill the process at the prompt' case: state comes back from Postgres."""
    logger = RunLogger(session_factory)
    tools = StoreTools()
    thread_id = str(uuid.uuid4())
    run_id = logger.start_run(thread_id, "r")
    config = run_config(thread_id, LIMITS)
    async with postgres_checkpointer(DB_URL) as cp:
        graph = build_graph(FakeLLM([EVENT, BOOTH]), TOOLS, "s", tools, cp, LIMITS, MODEL, logger)  # type: ignore[arg-type]
        paused = await graph.ainvoke({"request": "r", "run_id": run_id, "approval_policy": "human"}, config)
        assert paused["__interrupt__"]
    # ...process dies here...
    async with postgres_checkpointer(DB_URL) as cp:
        graph = build_graph(FakeLLM(), TOOLS, "s", tools, cp, LIMITS, MODEL, logger)  # type: ignore[arg-type]
        snapshot = await graph.aget_state(config)
        assert snapshot.next == ("approval",) and snapshot.interrupts[0].value["kind"] == "plan"
        assert tools.calls == []  # nothing ran before approval
        await graph.ainvoke(Command(resume={"action": "approve"}), config)
        final = (await graph.aget_state(config)).values
    assert final["outcome"] == "completed" and tools.calls == ["create_event", "create_booth"]


# ---------------------------------------------------------------- retry after an uncertain write (Milestone 6a)
class FaultyStore(StoreTools):
    """create_booth fails once: before the write ("not sent") or after it ("response lost")."""

    def __init__(self, when: str, error: dict[str, Any]) -> None:
        super().__init__()
        self.when, self.error, self.fired = when, error, 0

    async def __call__(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        if name == "create_booth" and not self.fired:
            self.fired = 1
            if self.when == "before":
                self.calls.append(name)
                return ToolOutcome(ok=False, error=self.error)
            await super().__call__(name, args)  # the API commits the booth...
            return ToolOutcome(ok=False, error=self.error)  # ...but we never hear back
        return await super().__call__(name, args)


async def _run_auto(tools: StoreTools, session_factory: sessionmaker) -> tuple[dict, str]:
    from agent.checkpoint import memory_checkpointer

    logger = RunLogger(session_factory)
    run_id = logger.start_run("t", "r", approval_policy="auto")
    graph = build_graph(FakeLLM([EVENT, BOOTH]), TOOLS, "s", tools, memory_checkpointer(), LIMITS, MODEL, logger)  # type: ignore[arg-type]
    config = run_config(str(uuid.uuid4()), LIMITS)
    await graph.ainvoke({"request": "r", "run_id": run_id, "approval_policy": "auto"}, config)
    return (await graph.aget_state(config)).values, run_id


LOST = {"error": "api_response_lost", "detail": "read timed out", "status": 503}
SERVER_ERROR = {"error": "http_error", "detail": "Internal Server Error", "status": 500}
NOT_SENT = {"error": "api_unreachable", "detail": "connection refused", "status": 503}


@pytest.mark.parametrize("error", [LOST, SERVER_ERROR], ids=["response_lost", "5xx_after_write"])
async def test_retry_after_a_possible_write_reconciles_instead_of_recreating(
        error: dict, session_factory: sessionmaker) -> None:
    tools = FaultyStore("after", error)
    state, run_id = await _run_auto(tools, session_factory)
    assert tools.fired == 1                                  # the fault really happened
    assert state["outcome"] == "completed" and state["retries"] == 1
    assert tools.count("booths") == 1                        # no duplicate
    assert tools.calls.count("create_booth") == 1            # never re-created blindly
    rows = actions(session_factory, run_id)
    booth_rows = [r for r in rows if r[1] == "create_booth"]
    assert [r[2] for r in booth_rows] == ["ok"] and "reconciled" in booth_rows[0][3]  # original row corrected


async def test_retry_after_not_sent_creates_again(session_factory: sessionmaker) -> None:
    tools = FaultyStore("before", NOT_SENT)
    state, run_id = await _run_auto(tools, session_factory)
    assert state["outcome"] == "completed" and tools.fired == 1
    assert tools.count("booths") == 1 and tools.calls.count("create_booth") == 2  # nothing to find: real retry
    assert [r[2] for r in actions(session_factory, run_id) if r[1] == "create_booth"] == ["error", "ok"]
