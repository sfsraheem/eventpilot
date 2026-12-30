"""Command-line runner (the FastAPI/WebSocket runner arrives in Milestone 5).

    uv run python -m agent.run "Set up a 1-day meetup called PyDubai on 2027-04-10 with 3 sessions"
    uv run python -m agent.run --resume <thread_id>     # continue after a crash / restart
    uv run python -m agent.run --rollback <run_id>      # delete what a run created (asks first)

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

from agent.checkpoint import postgres_checkpointer
from agent.config import get_agent_settings
from agent.graph import build_graph, run_config
from agent.llm import get_chat_model
from agent.rollback import logged, rollback, rollback_targets
from agent.tools import load_schema_doc, load_tool_specs, make_tool_caller, mcp_session
from app.config import get_settings
from app.db import SessionLocal
from observability.logging import configure_logging
from observability.run_logger import RunLogger
from observability.tracing import configure_langsmith


def show_approval_request(payload: dict[str, Any]) -> None:
    if payload["kind"] == "replan":
        print("\n=== Replan: changes to the remaining steps ===")
        for line in payload["diff"]:
            print(f"  {line}")
    else:
        print("\n=== Plan ===")
        for s in payload["steps"]:
            print(f"  [{s['index']}] {s['tool']}({json.dumps(s['args'], ensure_ascii=False)})")
    if dropped := payload.get("dropped_requirements"):
        print("\n  !! NOT INCLUDED (approving means going ahead without these):")
        for d in dropped:
            print(f"  !! - {d['requirement']} [{d['reason_code']}]: {d['detail']}")
        print()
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


async def drive(graph: Any, config: dict[str, Any], first_input: Any) -> dict[str, Any]:
    """Run until the graph finishes, answering each approval interrupt at the prompt."""
    result = await graph.ainvoke(first_input, config)
    while result.get("__interrupt__"):
        payload = result["__interrupt__"][0].value
        show_approval_request(payload)
        result = await graph.ainvoke(Command(resume=await ask_decision(payload["kind"])), config)
    return (await graph.aget_state(config)).values


async def run_agent(request: str | None, thread_id: str | None) -> dict[str, Any]:
    """Start a new run (`request`) or resume one (`thread_id`). State lives in Postgres,
    so a run survives the process dying: resume it with --resume <thread_id>."""
    settings = get_agent_settings()
    limits = settings.limits()
    logger = RunLogger(SessionLocal)
    started = datetime.now(timezone.utc)
    resuming = thread_id is not None
    thread_id = thread_id or str(uuid.uuid4())
    config = run_config(thread_id, limits)

    async with mcp_session("agent", settings.event_api_url) as session, \
            postgres_checkpointer(get_settings().database_url) as checkpointer:
        graph = build_graph(
            llm=get_chat_model(settings),
            tools=await load_tool_specs(session),
            schema_doc=await load_schema_doc(session),
            call_tool=make_tool_caller(session),
            checkpointer=checkpointer,
            limits=limits,
            model=settings.llm_model,
            logger=logger,
        )
        if resuming:
            snapshot = await graph.aget_state(config)
            if not snapshot.values:
                raise SystemExit(f"No run found for thread {thread_id}")
            if not snapshot.next:
                print("This run already finished.")
                return snapshot.values
            run_id = snapshot.values["run_id"]
            print(f"Resuming thread {thread_id} at: {', '.join(snapshot.next)}")
            if snapshot.interrupts:  # it was waiting for approval
                payload = snapshot.interrupts[0].value
                show_approval_request(payload)
                first_input: Any = Command(resume=await ask_decision(payload["kind"]))
            else:
                first_input = None  # continue from the last checkpoint
            started = None  # latency is measured from the run's original start
        else:
            run_id = logger.start_run(thread_id, request or "", approval_policy="human")
            print(f"Run {run_id}  (thread {thread_id}; resume with --resume {thread_id})")
            first_input = {"request": request, "run_id": run_id, "approval_policy": "human"}

        state = await drive(graph, config, first_input)

    logger.finish_run(run_id, state, started)
    return state


async def run_rollback(run_id: str, ask: bool = True) -> None:
    """Show what a run created, ask for approval, then delete it newest first through a
    separate MCP process in "rollback" mode (the only mode with delete tools)."""
    settings = get_agent_settings()
    logger = RunLogger(SessionLocal)
    targets = rollback_targets(SessionLocal, run_id)
    if not targets:
        print("Nothing to roll back.")
        return
    print(f"\n=== Rollback: {len(targets)} object(s) created by run {run_id}, newest first ===")
    for t in targets:
        print(f"  seq {t.seq}: {t.target_type} {t.target_id}")
    if ask and (await ask_decision("rollback"))["action"] != "approve":
        print(f"Rollback not run. To run it later: --rollback {run_id}")
        return
    async with mcp_session("rollback", settings.event_api_url) as session:
        report = await rollback(targets, logged(make_tool_caller(session), logger, run_id))
    print(f"Deleted: {len(report.deleted)}, already gone: {len(report.already_gone)}")
    for target, why in report.kept:
        print(f"  kept {target.target_type} {target.target_id}: {why}")
    for target, why in report.failed:
        print(f"  FAILED {target.target_type} {target.target_id}: {why}")
    print("Rollback complete." if report.complete else "Rollback finished with objects left behind (see above).")


def print_result(state: dict[str, Any]) -> None:
    print("\n=== Steps ===")
    for s in state.get("plan", []):
        print(f"  [{s.index}] {s.status:8} {s.tool} {s.error or ''}")
    print("\n=== Summary ===")
    print(state.get("summary", ""))


def should_offer_rollback(state: dict[str, Any]) -> bool:
    """After a run that stopped (failed, rejected at a replan, aborted) with objects left
    behind. Not for "partial": those objects were approved and are meant to stay."""
    return (state.get("outcome") not in ("completed", "partial")
            and any(s.status == "done" for s in state.get("plan", [])))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run, resume or roll back an EventPilot request")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("request", nargs="?", help="what to set up")
    group.add_argument("--resume", metavar="THREAD_ID", help="continue a run that was interrupted")
    group.add_argument("--rollback", metavar="RUN_ID", help="delete what a run created (asks first)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    configure_logging()            # eventpilot.* logs (incl. per-node timing) as JSON on stderr
    if configure_langsmith():
        print("LangSmith tracing is on (project: eventpilot).")

    if args.rollback:
        asyncio.run(run_rollback(args.rollback))
        return
    state = asyncio.run(run_agent(args.request, args.resume))
    print_result(state)
    if state.get("outcome") == "partial":
        print(f"\nPart of the request was left out. To undo the rest: --rollback {state['run_id']}")
    if should_offer_rollback(state):
        print(f"\nThe run stopped ({state.get('outcome')}) after creating some objects.")
        asyncio.run(run_rollback(state["run_id"]))


if __name__ == "__main__":
    main()
