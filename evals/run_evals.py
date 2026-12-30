"""Run the eval cases end to end and print the report (SPEC §12).

    uv run python -m evals.run_evals                     # all cases (real LLM: ~$0.3)
    uv run python -m evals.run_evals --case conflict     # one case (repeatable)
    uv run python -m evals.run_evals --list              # list cases, no LLM calls

Each case: empty eval DB -> setup (documents, events) -> agent run with approval
policy "auto" -> checks against the database and run metrics.
"""

import argparse
import asyncio
import logging
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from agent.checkpoint import memory_checkpointer
from agent.config import get_agent_settings
from agent.graph import build_graph, run_config
from agent.llm import get_chat_model
from agent.tools import load_schema_doc, load_tool_specs, make_tool_caller, mcp_session
from langgraph.types import Command
from app.config import get_settings
from app.models import AgentAction, AgentRun
from evals.checks import EvalContext, run_check
from evals.env import EventApiProcess, ensure_database, reset
from evals.faults import FaultInjector
from evals.report import save
from observability.logging import configure_logging
from observability.run_logger import RunLogger
from observability.tracing import configure_langsmith

CASES_FILE = Path("evals/cases.yaml")


def load_cases(path: Path = CASES_FILE) -> list[dict[str, Any]]:
    return yaml.safe_load(path.read_text())["cases"]


def render_request(text: str, refs: dict[str, str], today: date) -> str:
    text = text.replace("{today}", today.isoformat())
    return re.sub(r"\{ref:(\w+)\}", lambda m: refs[m.group(1)], text)


async def setup_case(setup: dict[str, Any], api: httpx.AsyncClient) -> dict[str, str]:
    """Upload documents and create pre-existing events/sessions. Returns ref -> event id."""
    for doc in setup.get("documents", []):
        path = Path(doc)
        r = await api.post("/documents", files={"file": (path.name, path.read_bytes())})
        r.raise_for_status()
    refs: dict[str, str] = {}
    for event in setup.get("events", []):
        r = await api.post("/events", json=event["body"])
        r.raise_for_status()
        refs[event["ref"]] = r.json()["id"]
        for session in event.get("sessions", []):
            (await api.post(f"/events/{refs[event['ref']]}/sessions", json=session)).raise_for_status()
    return refs


async def snapshot(api: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Every event in the eval DB with its speakers, sessions and booths."""
    events = (await api.get("/events")).json()
    for e in events:
        for kind in ("speakers", "sessions", "booths"):
            e[kind] = (await api.get(f"/events/{e['id']}/{kind}")).json()
    return events


class Harness:
    def __init__(self, api_url: str, session_factory: sessionmaker) -> None:
        self.settings = get_agent_settings()
        self.limits = self.settings.limits()
        self.api_url = api_url
        self.sessions = session_factory
        self.logger = RunLogger(session_factory)
        self.llm = get_chat_model(self.settings)

    async def run_case(self, case: dict[str, Any], mcp: Any, tools: Any, schema_doc: str,
                       engine: Any, today: date) -> dict[str, Any]:
        reset(engine)
        async with httpx.AsyncClient(base_url=self.api_url, timeout=60) as api:
            refs = await setup_case(case.get("setup", {}), api)
            request = render_request(case["request"], refs, today)
            thread_id = str(uuid.uuid4())
            policy = case.get("approval", "auto")  # "human": a scripted approver says yes and we record each request
            run_id = self.logger.start_run(thread_id, request, approval_policy=policy)
            injector = FaultInjector(make_tool_caller(mcp), case.get("faults"))
            graph = build_graph(self.llm, tools, schema_doc, injector, memory_checkpointer(),
                                self.limits, self.settings.llm_model, self.logger)
            config = run_config(thread_id, self.limits, run_name=f"eval:{case['id']}",
                                tags=["eval", case["id"]], metadata={"case": case["id"]})
            error, approvals = None, []
            try:
                result = await graph.ainvoke({"request": request, "run_id": run_id, "approval_policy": policy}, config)
                while result.get("__interrupt__"):
                    approvals.append(result["__interrupt__"][0].value)
                    result = await graph.ainvoke(Command(resume={"action": "approve"}), config)
            except Exception as exc:  # a crash is a result, not a reason to stop the eval
                error = f"{type(exc).__name__}: {exc}"
            state = (await graph.aget_state(config)).values
            self.logger.finish_run(run_id, state)
            events = await snapshot(api)

        with self.sessions() as db:
            run = db.get(AgentRun, uuid.UUID(run_id))
            rows = db.scalars(select(AgentAction).where(AgentAction.run_id == uuid.UUID(run_id))
                              .order_by(AgentAction.seq)).all()
            created = [(a.target_type, str(a.target_id)) for a in rows if a.status == "ok" and a.target_id]
            actions = [{"seq": a.seq, "step": a.step_index, "tool": a.tool_name, "status": a.status,
                        "note": a.error_message} for a in rows]
            metrics = {"outcome": state.get("outcome"), "steps": run.total_steps, "retries": run.retries,
                       "replans": run.replans, "hallucinated_tools": run.hallucinated_tools,
                       "llm_calls": state.get("llm_calls", 0), "cost_usd": run.cost_usd,
                       "latency_ms": run.latency_ms}

        faults = {"fired": dict(injector.fired), "reached": dict(injector.reached)}
        ctx = EvalContext(case=case, state=state, run=metrics, events=events, created=created, refs=refs,
                          today=today, actions=actions, approvals=approvals, faults=faults)
        checks = [run_check(ctx, spec).__dict__ for spec in case["checks"]]
        return {"id": case["id"], "name": case["name"], "request": request, "run_id": run_id,
                "success": error is None and all(c["passed"] for c in checks),
                "checks": checks, "metrics": metrics, "error": error, "known_gap": case.get("known_gap"),
                "assumptions": state.get("assumptions", []),
                "dropped_requirements": state.get("dropped_requirements", []), "faults": faults,
                "approvals": [a.get("kind") for a in approvals]}


async def run_all(cases: list[dict[str, Any]], max_total_cost: float) -> dict[str, Any]:
    eval_url = ensure_database(get_settings().database_url)
    engine = create_engine(eval_url)
    api = EventApiProcess(eval_url)
    results: list[dict[str, Any]] = []
    try:
        api.wait_ready()
        harness = Harness(api.url, sessionmaker(bind=engine, expire_on_commit=False))
        async with mcp_session("agent", api.url) as mcp:
            tools, schema_doc = await load_tool_specs(mcp), await load_schema_doc(mcp)
            spent = 0.0
            for case in cases:
                if spent >= max_total_cost:  # budget guard across the whole eval run
                    results.append({"id": case["id"], "name": case["name"], "success": False, "skipped": True,
                                    "checks": [], "metrics": None,
                                    "error": f"skipped: total cost ${spent:.2f} reached the ${max_total_cost} limit"})
                    continue
                print(f"→ {case['id']}: {case['name']}", flush=True)
                result = await harness.run_case(case, mcp, tools, schema_doc, engine, date.today())
                spent += result["metrics"]["cost_usd"] or 0.0
                passed = sum(c["passed"] for c in result["checks"])
                print(f"  {'PASS' if result['success'] else 'FAIL'} {passed}/{len(result['checks'])} checks, "
                      f"${result['metrics']['cost_usd']:.4f}", flush=True)
                results.append(result)
    finally:
        api.stop()
        engine.dispose()
    return {"started_at": datetime.now(timezone.utc).isoformat(), "model": get_agent_settings().llm_model,
            "cases": results}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run EventPilot evals")
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    parser.add_argument("--max-total-cost", type=float, default=2.0, help="stop starting cases after this many USD")
    parser.add_argument("--list", action="store_true", help="list the cases and exit (no LLM calls)")
    args = parser.parse_args()

    cases = load_cases()
    if args.list:
        for c in cases:
            print(f"{c['id']:18} {c['name']}  ({len(c['checks'])} checks)")
        return
    if args.case:
        unknown = set(args.case) - {c["id"] for c in cases}
        if unknown:
            raise SystemExit(f"unknown case(s): {sorted(unknown)}")
        cases = [c for c in cases if c["id"] in args.case]

    logging.basicConfig(level=logging.WARNING)
    configure_logging(logging.WARNING)  # per-node timing is INFO: too noisy for a 10-case run
    if configure_langsmith():
        print("LangSmith tracing is on: runs are tagged 'eval' and with their case id.")
    results = asyncio.run(run_all(cases, args.max_total_cost))
    print()
    print(save(results))


if __name__ == "__main__":
    main()
