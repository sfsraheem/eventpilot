"""Command-line runner (the FastAPI/WebSocket runner arrives in Milestone 5).

    uv run python -m agent.run "Set up a 1-day meetup called PyDubai on 2027-04-10 with 3 sessions"

Every plan, and every replan that changes something, needs your approval at the prompt.
There is no auto-approve flag here: only the eval runner may use policy "auto".
If input ends (EOF) at an approval prompt, the plan counts as rejected (fail closed).

Needs the Event API running (uvicorn app.main:app --port 8000).
"""

import argparse
import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from langgraph.types import Command

from agent.checkpoint import memory_checkpointer
from agent.config import get_agent_settings
from agent.graph import build_graph, run_config
from agent.llm import get_chat_model
from agent.tools import load_schema_doc, load_tool_specs, make_tool_caller, mcp_session
from app.db import SessionLocal
from observability.run_logger import RunLogger


def show_approval_request(payload: dict[str, Any]) -> None:
    if payload["kind"] == "replan":
        print("\n=== Replan: changes to the remaining steps ===")
        for line in payload["diff"]:
            print(f"  {line}")
    else:
        print("\n=== Plan ===")
        for s in payload["steps"]:
            print(f"  [{s['index']}] {s['tool']}({json.dumps(s['args'], ensure_ascii=False)})")
    for a in payload.get("assumptions", []):
        print(f"  assumption: {a}")


async def ask_decision(kind: str) -> dict[str, str]:
    try:
        answer = await asyncio.to_thread(input, f"\nApprove this {kind}? [y/N] ")
    except EOFError:
        print("\n(no input: treating as rejected)")
        return {"action": "reject", "reason": "no approver available (input closed)"}
    if answer.strip().lower() in {"y", "yes"}:
        return {"action": "approve"}
    return {"action": "reject", "reason": "rejected at the prompt"}


async def run_request(request: str) -> dict[str, Any]:
    settings = get_agent_settings()
    limits = settings.limits()
    logger = RunLogger(SessionLocal)
    started = datetime.now(timezone.utc)
    thread_id = str(uuid.uuid4())
    config = run_config(thread_id, limits)

    async with mcp_session("agent", settings.event_api_url) as session:
        graph = build_graph(
            llm=get_chat_model(settings),
            tools=await load_tool_specs(session),
            schema_doc=await load_schema_doc(session),
            call_tool=make_tool_caller(session),
            checkpointer=memory_checkpointer(),  # Postgres in Milestone 4b
            limits=limits,
            model=settings.llm_model,
            logger=logger,
        )
        run_id = logger.start_run(thread_id, request, approval_policy="human")
        result = await graph.ainvoke(
            {"request": request, "run_id": run_id, "approval_policy": "human"}, config)

        # Each interrupt is an approval request; answer it and resume the same thread.
        while result.get("__interrupt__"):
            payload = result["__interrupt__"][0].value
            show_approval_request(payload)
            decision = await ask_decision(payload["kind"])
            result = await graph.ainvoke(Command(resume=decision), config)

        state = (await graph.aget_state(config)).values

    logger.finish_run(run_id, state, started)
    return state


def main() -> None:
    parser = argparse.ArgumentParser(description="Run an EventPilot request")
    parser.add_argument("request")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    state = asyncio.run(run_request(args.request))

    print("\n=== Steps ===")
    for s in state.get("plan", []):
        print(f"  [{s.index}] {s.status:8} {s.tool} {s.error or ''}")
    print("\n=== Summary ===")
    print(state.get("summary", ""))


if __name__ == "__main__":
    main()
