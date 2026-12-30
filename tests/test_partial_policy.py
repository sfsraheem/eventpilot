"""Requests that can only be done in part: dropped requirements, the outcomes `partial`
and `rejected_infeasible`, and the code checks behind the model's own report.
Fake LLM and fake tools: no API cost, no network."""

import re
import uuid
from pathlib import Path
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from agent.events import to_events
from agent.guardrails import GuardrailViolation, request_count_problems
from agent.nodes.executor import make_executor
from agent.nodes.planner import decode_plan
from agent.nodes.summarizer import summarizer
from agent.run import should_offer_rollback, show_approval_request
from agent.state import DroppedRequirement, Outcome, PlanOutput, Step
from app.models import AgentRun
from observability.run_logger import RunLogger
from tests.test_agent_graph import BOOTH, EVENT, KEYNOTE, OVERLAP, PANEL_A, PANEL_B, FakeLLM, FakeTools, S, run
from tests.test_runner import make_app, read_until

LATE = DroppedRequirement(requirement="Late Talk on 5 June", reason_code="conflict", detail="Outside the event dates.")
EMAIL = DroppedRequirement(requirement="Email the attendees", reason_code="unsupported", detail="No tool sends email.")
YES, NO = {"action": "approve"}, {"action": "reject", "reason": "all or nothing"}
PANEL_CLASH = ({"title": "Panel", "room": "Room A"}, [OVERLAP])


# ---------------------------------------------------------------- first plan
@pytest.mark.anyio
async def test_auto_with_a_dropped_requirement_writes_nothing() -> None:
    tools = FakeTools()
    state, _ = await run(FakeLLM(([EVENT, KEYNOTE], [LATE])), tools)
    assert tools.calls == []
    assert state["outcome"] == "rejected_infeasible"
    assert [s.status for s in state["plan"]] == ["skipped", "skipped"]
    assert "Late Talk on 5 June (conflict): Outside the event dates." in state["summary"]


@pytest.mark.anyio
async def test_human_approves_the_omission_and_gets_partial(session_factory: sessionmaker) -> None:
    logger = RunLogger(session_factory)
    run_id = logger.start_run("t", "x")
    tools = FakeTools()
    state, seen = await run(FakeLLM(([EVENT, KEYNOTE], [LATE])), tools, policy="human", decisions=[YES],
                            logger=logger, run_id=run_id)
    logger.finish_run(run_id, state)
    assert seen[0]["dropped_requirements"] == [LATE.model_dump()]  # shown before approving
    assert state["outcome"] == "partial" and len(tools.calls) == 2
    with session_factory() as db:
        row = db.get(AgentRun, uuid.UUID(run_id))
    assert row is not None and (row.status, row.success) == ("partial", False)
    assert "Late Talk" in row.final_summary


@pytest.mark.anyio
async def test_human_rejects_the_omission() -> None:
    tools = FakeTools()
    state, _ = await run(FakeLLM(([EVENT, KEYNOTE], [LATE])), tools, policy="human", decisions=[NO])
    assert state["outcome"] == "rejected" and tools.calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("policy", ["auto", "human"])
async def test_nothing_dropped_is_still_completed(policy: str) -> None:
    state, _ = await run(FakeLLM([EVENT, KEYNOTE]), FakeTools(), policy=policy, decisions=[YES])
    assert state["outcome"] == "completed" and state["dropped_requirements"] == []


@pytest.mark.anyio
@pytest.mark.parametrize("policy", ["auto", "human"])
async def test_empty_plan_with_reasons_ends_without_asking(policy: str) -> None:
    tools = FakeTools()
    state, seen = await run(FakeLLM(([], [EMAIL])), tools, policy=policy)
    assert state["outcome"] == "rejected_infeasible"
    assert seen == [] and tools.calls == []


@pytest.mark.anyio
async def test_empty_plan_without_reasons_is_sent_back() -> None:
    llm = FakeLLM([], [EVENT])
    state, _ = await run(llm, FakeTools())
    assert state["outcome"] == "completed"
    assert "plan has no steps" in llm.prompts[1][-1].content

    state, _ = await run(FakeLLM([], [], []), FakeTools())
    assert state["outcome"] == "failed" and "plan has no steps" in state["error"]


# ---------------------------------------------------------------- replans
@pytest.mark.anyio
async def test_auto_replan_drops_after_objects_were_created() -> None:
    tools = FakeTools(PANEL_CLASH)
    llm = FakeLLM([EVENT, KEYNOTE, PANEL_A, BOOTH], ([BOOTH.model_copy(update={"index": 2})], [LATE]))
    state, _ = await run(llm, tools)
    assert state["outcome"] == "partial"
    assert [s.status for s in state["plan"]] == ["done", "done", "failed", "skipped"]
    assert [c[0] for c in tools.calls] == ["create_event", "add_session", "add_session"]  # no booth, no delete
    assert "Rollback can remove them" in state["summary"]


@pytest.mark.anyio
async def test_auto_replan_drops_before_anything_was_created() -> None:
    tools = FakeTools(({}, [OVERLAP]))  # the very first write fails
    on_existing = S(0, "add_session", **{**KEYNOTE.args, "event_id": "e1"})
    state, _ = await run(FakeLLM([on_existing, S(1, "get_event", event_id="e1")],
                                 ([S(0, "get_event", event_id="e1")], [LATE])), tools)
    assert state["outcome"] == "rejected_infeasible" and len(tools.calls) == 1


@pytest.mark.anyio
async def test_reading_first_does_not_count_as_created() -> None:
    tools = FakeTools(({"title": "Keynote"}, [OVERLAP]))
    session = S(1, "add_session", **{**KEYNOTE.args, "event_id": "e1"})
    state, _ = await run(FakeLLM([S(0, "get_event", event_id="e1"), session], ([], [LATE])), tools)
    assert state["outcome"] == "rejected_infeasible"


@pytest.mark.anyio
async def test_human_replan_keeps_earlier_drops_and_adds_new_ones() -> None:
    llm = FakeLLM(([EVENT, KEYNOTE, PANEL_A, BOOTH], [EMAIL]),
                  ([BOOTH.model_copy(update={"index": 2})], [EMAIL, LATE]))  # repeats an old one
    state, seen = await run(llm, FakeTools(PANEL_CLASH), policy="human", decisions=[YES, YES])
    both = [EMAIL.model_dump(), LATE.model_dump()]
    assert seen[1]["kind"] == "replan" and seen[1]["dropped_requirements"] == both
    assert state["outcome"] == "partial" and state["dropped_requirements"] == both
    assert "Email the attendees" in llm.prompts[1][-1].content  # the replanner sees what's already out


@pytest.mark.anyio
async def test_human_replan_without_new_drops_stays_partial() -> None:
    llm = FakeLLM(([EVENT, KEYNOTE, PANEL_A], [EMAIL]), [PANEL_B])
    state, _ = await run(llm, FakeTools(PANEL_CLASH), policy="human", decisions=[YES, YES])
    assert all(s.status == "done" for s in state["plan"]) and state["outcome"] == "partial"


@pytest.mark.anyio
async def test_human_replan_with_nothing_left_ends_without_asking() -> None:
    state, seen = await run(FakeLLM([EVENT, KEYNOTE, PANEL_A], ([], [LATE])), FakeTools(PANEL_CLASH),
                            policy="human", decisions=[YES])
    assert state["outcome"] == "partial" and len(seen) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("silent", [[], [BOOTH.model_copy(update={"index": 2})]], ids=["empty", "fewer-creates"])
async def test_replan_cannot_drop_a_step_silently(silent: list) -> None:
    """An empty replan used to crash the executor (no step at current_step)."""
    llm = FakeLLM([EVENT, KEYNOTE, PANEL_A, BOOTH], silent, [PANEL_B, BOOTH])
    state, _ = await run(llm, FakeTools(PANEL_CLASH))
    assert state["outcome"] == "completed" and len(llm.prompts) == 3
    assert "dropped_requirements" in llm.prompts[2][-1].content


# ---------------------------------------------------------------- enforced in code
@pytest.mark.anyio
async def test_executor_refuses_an_auto_run_with_drops_even_if_approved() -> None:
    state = {"plan": [], "current_step": 0, "approved": True, "approval_policy": "auto",
             "dropped_requirements": [LATE.model_dump()]}
    with pytest.raises(GuardrailViolation, match="leaves something out"):
        await make_executor(FakeTools())(state)  # type: ignore[arg-type]


@pytest.mark.parametrize(("outcome", "expected"), [
    (None, "partial"), ("completed", "partial"), ("failed", "failed"), ("aborted", "aborted"), ("rejected", "rejected")])
def test_summarizer_never_says_completed_with_drops(outcome: str | None, expected: str) -> None:
    out = summarizer({"plan": [Step(index=0, tool="create_event", args={}, status="done")],  # type: ignore[typeddict-item]
                      "outcome": outcome, "dropped_requirements": [LATE.model_dump()]})
    assert out["outcome"] == expected


def test_decode_plan_carries_drops() -> None:
    plan, problems = decode_plan(PlanOutput(steps=[], dropped_requirements=[LATE]))
    assert plan.dropped_requirements == [LATE] and problems == []


def test_model_must_answer_the_dropped_question() -> None:
    assert "dropped_requirements" in PlanOutput.model_json_schema()["required"]


# ---------------------------------------------------------------- count check
def plan_of(sessions: int = 0, speakers: int = 0, booths: int = 0, event: bool = True) -> list:
    tools = ["create_event"] * event + ["add_session"] * sessions + ["add_speaker"] * speakers + ["create_booth"] * booths
    return [S(i, t) for i, t in enumerate(tools)]


@pytest.mark.parametrize(("request_text", "plan"), [
    ("A conference with 6 sessions, 4 speakers from the attached brief, and 10 sponsor booths.", plan_of(6, 4, 10)),
    ("three one-hour sessions in Room A", plan_of(3)),
    ("3 sessions", plan_of(5)),  # more than asked isn't an omission
])
def test_count_check_match(request_text: str, plan: list) -> None:
    assert request_count_problems(request_text, plan) == []


@pytest.mark.parametrize(("request_text", "plan", "expected"), [
    ("An event with 3 sessions in Room A.", plan_of(2), "asks for 3 sessions but the plan creates 2"),
    ("Three one-hour sessions.", plan_of(0), "asks for 3 sessions but the plan creates 0"),
    ("6 sessions, 4 speakers and 10 sponsor booths", plan_of(6, 4, 9), "asks for 10 booths but the plan creates 9"),
    ("two gold sponsor booths, Acme and Globex", plan_of(booths=1), "asks for 2 booths but the plan creates 1"),
    ("4 speakers from the brief", plan_of(speakers=1), "asks for 4 speakers but the plan creates 1"),
    ("On 10 March 2027, 3 sessions", plan_of(1), "asks for 3 sessions"),
])
def test_count_check_mismatch(request_text: str, plan: list, expected: str) -> None:
    problems = request_count_problems(request_text, plan)
    assert len(problems) == 1 and expected in problems[0]


@pytest.mark.parametrize("request_text", [
    "about 5 sessions", "up to 5 sessions", "at most 5 sessions", "3-5 sessions", "3–5 sessions", "3 to 5 sessions",
    "3 or 4 sessions", "between 3 and 5 sessions", "5 sessions or so", "5 sessions per day", "5 sessions if possible",
    "the event already has 5 sessions", "move the 5 sessions to Room B", "don't add 5 sessions",
    "2 sessions on day one and 3 sessions on day two", "Day 2 sessions start at 9", "Room 2 sessions",
    "a few sessions", "2-hour sessions", "2 hour sessions", "3 speakers and sessions", 'called "10 sessions"',
    "called Top 10 Sessions", "5 more sessions",
])
def test_count_check_skips_ambiguous_wording(request_text: str) -> None:
    assert [p for p in request_count_problems(request_text, plan_of(speakers=3)) if "sessions" in p] == []


def test_count_check_skips_speakers_of_an_existing_event() -> None:
    assert request_count_problems("add 2 sessions with 2 speakers", plan_of(2, event=False)) == []


@pytest.mark.anyio
async def test_count_mismatch_goes_back_to_the_planner() -> None:
    tools = FakeTools()
    panel = PANEL_B.model_copy(update={"index": 2})
    llm = FakeLLM([EVENT, KEYNOTE], [EVENT, KEYNOTE, panel])
    state, _ = await run(llm, tools, request="An event with 2 sessions")
    assert state["outcome"] == "completed" and state["replans"] == 1
    assert "asks for 2 sessions but the plan creates 1" in llm.prompts[1][-1].content

    # The model may answer by admitting the omission instead; then the policy applies.
    state, _ = await run(FakeLLM([EVENT, KEYNOTE], ([EVENT, KEYNOTE], [LATE])), FakeTools(), request="2 sessions")
    assert state["outcome"] == "rejected_infeasible"


@pytest.mark.anyio
async def test_count_check_is_skipped_when_something_is_listed_as_dropped() -> None:
    llm = FakeLLM(([EVENT, KEYNOTE], [LATE]))
    state, _ = await run(llm, FakeTools(), policy="human", decisions=[YES], request="2 sessions")
    assert state["outcome"] == "partial" and len(llm.prompts) == 1


# ---------------------------------------------------------------- CLI, stream, page
def test_cli_shows_drops_and_offers_rollback_only_when_stopped(capsys: pytest.CaptureFixture[str]) -> None:
    show_approval_request({"kind": "plan", "steps": [], "dropped_requirements": [LATE.model_dump()]})
    out = capsys.readouterr().out
    assert "NOT INCLUDED" in out and "Late Talk on 5 June [conflict]" in out
    done = [Step(index=0, tool="create_event", args={}, status="done")]
    assert should_offer_rollback({"outcome": "failed", "plan": done})
    assert not should_offer_rollback({"outcome": "partial", "plan": done})
    assert not should_offer_rollback({"outcome": "rejected_infeasible", "plan": []})


def test_partial_run_over_the_websocket() -> None:
    with TestClient(make_app(FakeLLM(([EVENT], [LATE])), FakeTools())) as client:
        tid = client.post("/agent/runs", json={"request": "x"}).json()["thread_id"]
        with client.websocket_connect(f"/agent/runs/{tid}/stream") as ws:
            waiting = read_until(ws, "awaiting_approval")
            client.post(f"/agent/runs/{tid}/approve")
            end = read_until(ws, "failed", "completed")[-1]
        snapshot = client.get(f"/agent/runs/{tid}").json()
    plan_ready = next(e for e in waiting if e["type"] == "plan_ready")
    assert plan_ready["data"]["dropped_requirements"] == waiting[-1]["data"]["dropped_requirements"] == [LATE.model_dump()]
    assert end["type"] == "failed" and end["data"]["outcome"] == "partial"
    assert snapshot["status"] == "partial" and snapshot["dropped_requirements"] == [LATE.model_dump()]


@pytest.mark.parametrize("outcome", ["partial", "rejected_infeasible"])
def test_new_outcomes_are_never_a_completed_event(outcome: str) -> None:
    event = to_events("updates", {"summarizer": {"outcome": outcome, "summary": "s"}})[0]
    assert event["type"] == "failed" and event["data"]["outcome"] == outcome


def test_page_knows_every_outcome_and_never_parses_html() -> None:
    page = Path("static/index.html").read_text()
    listed = re.search(r"\[([^\]]*)\]\.includes\(d\.status\)", page)
    assert listed and set(re.findall(r'"(\w+)"', listed[1])) == set(get_args(Outcome))
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", page)
