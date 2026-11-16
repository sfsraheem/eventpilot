"""Command-line runner (the FastAPI/WebSocket runner arrives in Milestone 5).

    uv run python -m agent.run "Set up a 1-day meetup called PyDubai on 2027-04-10 with 3 sessions"
    uv run python -m agent.run --yes "..."     # skip the confirmation prompt

Needs the Event API running (uvicorn app.main:app --port 8000).
"""

import argparse
import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone

from agent.config import get_agent_settings
from agent.graph import build_graph, recursion_limit
from agent.llm import get_chat_model
from agent.state import AgentState
from agent.tools import load_schema_doc, load_tool_specs, make_tool_caller, mcp_session
from app.db import SessionLocal
from observability.run_logger import RunLogger


def print_plan(state: AgentState) -> None:
    print("\n=== Plan ===")
    for s in state["plan"]:
        print(f"  [{s.index}] {s.tool}({json.dumps(s.args, ensure_ascii=False)})")
    for a in state.get("assumptions", []):
        print(f"  assumption: {a}")


async def ask_confirm(state: AgentState) -> bool:
    print_plan(state)
    answer = await asyncio.to_thread(input, "\nExecute this plan? [y/N] ")
    return answer.strip().lower() in {"y", "yes"}


async def run_request(request: str, auto_approve: bool) -> AgentState:
    settings = get_agent_settings()
    logger = RunLogger(SessionLocal)
    started = datetime.now(timezone.utc)

    async with mcp_session("agent", settings.event_api_url) as session:
        tools = await load_tool_specs(session)
        schema_doc = await load_schema_doc(session)
        graph = build_graph(
            llm=get_chat_model(settings),
            tools=tools,
            schema_doc=schema_doc,
            call_tool=make_tool_caller(session),
            logger=logger,
            confirm=None if auto_approve else ask_confirm,
            max_steps=settings.max_steps,
        )
        thread_id = str(uuid.uuid4())
        run_id = logger.start_run(thread_id, request)
        state: AgentState = await graph.ainvoke(
            {"request": request, "run_id": run_id},
            config={"recursion_limit": recursion_limit(settings.max_steps)},
        )

    logger.finish_run(run_id, state, started)
    return state


def print_report(state: AgentState) -> None:
    if plan := state.get("plan"):
        print("\n=== Steps ===")
        for s in plan:
            detail = s.error if s.status == "failed" else ""
            print(f"  [{s.index}] {s.status:8} {s.tool} {detail}")
    if state.get("created_ids"):
        print("\n=== Created ===")
        for k, v in state["created_ids"].items():
            print(f"  {k}: {v}")
    if state.get("error"):
        print(f"\nRun failed: {state['error']}")
    print(f"\nTokens: {state.get('input_tokens', 0)} in / {state.get('output_tokens', 0)} out")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run an EventPilot request")
    parser.add_argument("request")
    parser.add_argument("--yes", action="store_true", help="execute without asking")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    state = asyncio.run(run_request(args.request, auto_approve=args.yes))
    if args.yes:
        print_plan(state)
    print_report(state)


if __name__ == "__main__":
    main()
