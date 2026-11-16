"""Graph tests with a fake LLM (fixed plan) and fake tools: no API cost, no network."""

import json
import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from agent.graph import build_graph, recursion_limit
from agent.state import Plan, PlannedStep, PlanOutput, PlanStepOutput
from agent.tools import ToolOutcome, ToolSpec
from app.models import AgentAction, AgentRun
from observability.run_logger import RunLogger

pytestmark = pytest.mark.anyio

TOOLS = [ToolSpec(n, "", {}) for n in ("create_event", "add_speaker", "add_session", "create_booth", "get_event")]


class FakeLLM:
    """Stands in for a chat model: with_structured_output(...).ainvoke() returns a fixed plan."""

    def __init__(self, plan: Plan, input_tokens: int = 100, output_tokens: int = 50) -> None:
        self.plan, self.calls = plan, 0
        self.raw = AIMessage(content="", usage_metadata={
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens})

    def with_structured_output(self, schema: Any, **kwargs: Any) -> "FakeLLM":
        return self

    async def ainvoke(self, messages: Any) -> dict:
        self.calls += 1
        # Mirror the real LLM contract: args arrive as JSON strings.
        parsed = PlanOutput(assumptions=self.plan.assumptions, steps=[
            PlanStepOutput(index=s.index, tool=s.tool, args_json=json.dumps(s.args), depends_on=s.depends_on)
            for s in self.plan.steps])
        return {"raw": self.raw, "parsed": parsed, "parsing_error": None}


class FakeTools:
    """Records calls; returns fresh ids; fails any call whose args match `fail_when`."""

    def __init__(self, fail_when: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail_when = fail_when or {}

    async def __call__(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        self.calls.append((name, args))
        if self.fail_when and all(args.get(k) == v for k, v in self.fail_when.items()):
            return ToolOutcome(ok=False, error={"error": "session_overlap", "detail": "Room A already booked", "status": 422})
        return ToolOutcome(ok=True, data={"id": str(uuid.uuid4()), **args})


def standard_plan() -> Plan:
    return Plan(assumptions=["Sessions are one hour"], steps=[
        PlannedStep(index=0, tool="create_event", args={"name": "DevSummit", "start_date": "2027-03-10", "end_date": "2027-03-10"}),
        PlannedStep(index=1, tool="add_speaker", args={"event_id": "$step0.id", "full_name": "Ali Khan"}, depends_on=[0]),
        PlannedStep(index=2, tool="add_session", args={"event_id": "$step0.id", "title": "Keynote", "room": "Room A",
                    "starts_at": "2027-03-10T10:00:00", "ends_at": "2027-03-10T11:00:00", "speaker_id": "$step1.id"}, depends_on=[0, 1]),
        PlannedStep(index=3, tool="add_session", args={"event_id": "$step0.id", "title": "Panel", "room": "Room A",
                    "starts_at": "2027-03-10T11:00:00", "ends_at": "2027-03-10T12:00:00"}, depends_on=[0]),
    ])


async def run(plan: Plan, tools: FakeTools, logger: RunLogger | None = None, run_id: str | None = None) -> dict:
    graph = build_graph(FakeLLM(plan), TOOLS, "schema", tools, logger=logger)  # type: ignore[arg-type]
    state = {"request": "set it up"} | ({"run_id": run_id} if run_id else {})
    return await graph.ainvoke(state, config={"recursion_limit": recursion_limit(60)})


async def test_happy_path_resolves_ids_and_runs_every_step() -> None:
    tools = FakeTools()
    state = await run(standard_plan(), tools)

    assert [s.status for s in state["plan"]] == ["done"] * 4
    event_id = state["plan"][0].result["id"]
    speaker_id = state["plan"][1].result["id"]
    # Placeholders were replaced with real ids before the calls.
    assert tools.calls[1][1]["event_id"] == event_id
    assert tools.calls[2][1]["speaker_id"] == speaker_id
    # The plan itself still holds the placeholders (args are never mutated).
    assert state["plan"][2].args["speaker_id"] == "$step1.id"
    assert state["created_ids"] == {
        "event_id": event_id, "speaker:Ali Khan": speaker_id,
        "session:Keynote": state["plan"][2].result["id"], "session:Panel": state["plan"][3].result["id"],
    }
    assert (state["input_tokens"], state["output_tokens"]) == (100, 50)
    assert state["assumptions"] == ["Sessions are one hour"]


async def test_failed_step_stops_the_run_and_skips_the_rest() -> None:
    tools = FakeTools(fail_when={"title": "Keynote"})
    state = await run(standard_plan(), tools)

    assert [s.status for s in state["plan"]] == ["done", "done", "failed", "skipped"]
    assert json.loads(state["plan"][2].error)["error"] == "session_overlap"
    assert len(tools.calls) == 3  # step 3 was never called


async def test_hallucinated_tool_rejects_plan_before_any_call() -> None:
    plan = standard_plan()
    plan.steps.append(PlannedStep(index=4, tool="delete_all_events", args={}))
    tools = FakeTools()
    state = await run(plan, tools)

    assert tools.calls == []
    assert state["hallucinated_tools"] == 1
    assert "unknown tool 'delete_all_events'" in state["error"]


async def test_long_plans_fit_the_recursion_limit() -> None:
    steps = [PlannedStep(index=0, tool="create_event", args={"name": "Big"})] + [
        PlannedStep(index=i, tool="create_booth", args={"event_id": "$step0.id", "booth_number": f"B{i}"}, depends_on=[0])
        for i in range(1, 60)
    ]
    state = await run(Plan(steps=steps), FakeTools())
    assert all(s.status == "done" for s in state["plan"])


async def test_audit_log_is_complete_and_ordered(session_factory: sessionmaker) -> None:
    logger = RunLogger(session_factory)
    run_id = logger.start_run("thread-1", "set it up")
    tools = FakeTools(fail_when={"title": "Panel"})
    state = await run(standard_plan(), tools, logger, run_id)

    with session_factory() as db:
        rows = db.scalars(select(AgentAction).where(AgentAction.run_id == uuid.UUID(run_id)).order_by(AgentAction.seq)).all()
    assert [r.seq for r in rows] == [1, 2, 3, 4]
    assert [(r.tool_name, r.status, r.target_type) for r in rows] == [
        ("create_event", "ok", "event"),
        ("add_speaker", "ok", "speaker"),
        ("add_session", "ok", "session"),
        ("add_session", "error", None),
    ]
    # Logged args are the *resolved* ones, and target ids match what was created.
    assert rows[1].args_json["event_id"] == state["plan"][0].result["id"]
    assert str(rows[2].target_id) == state["plan"][2].result["id"]
    assert rows[3].target_id is None and "session_overlap" in rows[3].error_message

    # The rollback query from docs/notes/decisions.md:
    with session_factory() as db:
        targets = db.scalars(select(AgentAction.target_type).where(
            AgentAction.run_id == uuid.UUID(run_id), AgentAction.status == "ok",
            AgentAction.target_id.is_not(None)).order_by(AgentAction.seq.desc())).all()
    assert targets == ["session", "speaker", "event"]


async def test_finish_run_records_metrics(session_factory: sessionmaker) -> None:
    from datetime import datetime, timezone

    logger = RunLogger(session_factory)
    run_id = logger.start_run("thread-2", "set it up")
    started = datetime.now(timezone.utc)
    state = await run(standard_plan(), FakeTools(fail_when={"title": "Panel"}), logger, run_id)
    logger.finish_run(run_id, state, started)

    with session_factory() as db:
        run_row = db.get(AgentRun, uuid.UUID(run_id))
    assert run_row is not None
    assert (run_row.status, run_row.success) == ("failed", False)
    assert (run_row.total_steps, run_row.failed_steps) == (4, 1)
    assert (run_row.input_tokens, run_row.output_tokens) == (100, 50)
    assert run_row.latency_ms is not None and len(run_row.plan_json) == 4
