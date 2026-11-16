import json
import logging

import pytest

from agent.graph import build_graph, run_config
from agent.checkpoint import memory_checkpointer
from observability.logging import JsonFormatter
from observability.tracing import configure_langsmith
from tests.test_agent_graph import EVENT, KEYNOTE, LIMITS, MODEL, OVERLAP, PANEL_A, PANEL_B, TOOLS, FakeLLM, FakeTools, run


def test_json_formatter_puts_extras_at_top_level() -> None:
    record = logging.LogRecord("eventpilot.x", logging.INFO, __file__, 1, "node_finished", None, None)
    record.node, record.ms = "planner", 12.5
    entry = json.loads(JsonFormatter().format(record))
    assert entry["msg"] == "node_finished" and entry["level"] == "info"
    assert entry["node"] == "planner" and entry["ms"] == 12.5 and "ts" in entry


def _timings(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [(r.node, r.status) for r in caplog.records if r.getMessage() == "node_finished"]


@pytest.mark.anyio
async def test_every_node_is_timed_with_run_id(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="eventpilot.nodes")
    tools = FakeTools(({"title": "Panel", "room": "Room A"}, [OVERLAP]))
    graph = build_graph(FakeLLM([EVENT, KEYNOTE, PANEL_A], [PANEL_B]), TOOLS, "s", tools, memory_checkpointer(), LIMITS, MODEL)  # type: ignore[arg-type]
    await graph.ainvoke({"request": "x", "run_id": "run-1", "approval_policy": "auto"}, run_config("t", LIMITS))
    timings = _timings(caplog)
    assert {node for node, _ in timings} == {"retrieve", "planner", "approval", "executor", "validator", "recovery", "summarizer"}
    records = [r for r in caplog.records if r.getMessage() == "node_finished"]
    assert all(r.run_id == "run-1" and r.ms >= 0 for r in records)


@pytest.mark.anyio
async def test_approval_pause_is_logged_as_interrupted_and_still_pauses(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="eventpilot.nodes")
    state, seen = await run(FakeLLM([EVENT]), FakeTools(), policy="human", decisions=[{"action": "approve"}])
    assert len(seen) == 1 and state["outcome"] == "completed"  # interrupt() still worked through the wrapper
    assert ("approval", "interrupted") in _timings(caplog) and ("approval", "ok") in _timings(caplog)


def test_langsmith_only_with_a_key(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import os

    # configure_langsmith writes os.environ directly; give it a throwaway copy so a fake
    # key can't leak into later tests (they would try to send traces to LangSmith).
    env = {k: v for k, v in os.environ.items() if not k.startswith("LANGSMITH_")}
    monkeypatch.setattr(os, "environ", env)
    monkeypatch.chdir(tmp_path)  # no .env here
    assert configure_langsmith() is False
    assert "LANGSMITH_TRACING" not in env  # nothing written when tracing is off
    (tmp_path / ".env").write_text("LANGSMITH_API_KEY=lsv2_test\n")
    assert configure_langsmith() is True and env["LANGSMITH_PROJECT"] == "eventpilot"
    assert env["LANGSMITH_TRACING"] == "true"
    env["LANGSMITH_TRACING"] = "false"  # explicit off wins
    assert configure_langsmith() is False
