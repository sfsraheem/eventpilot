"""The agent graph (SPEC §7):

    START → retrieve → planner → approval ──(rejected)──→ summarizer → END
                 ↑        │
                 │    (approved)
                 │        ↓
                 │    executor → validator ──(ok, more steps)──→ executor
                 │                   │                │
                 │               (failed)        (all done)──→ summarizer
                 │                   ↓
                 └──(replan)──── recovery ──(retry)──→ executor
                                     │
                                 (give up)──→ summarizer

`approval` uses interrupt(), so the graph needs a checkpointer (in-memory here;
Postgres in Milestone 4b).
"""

from typing import Any

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from agent.config import Limits
from agent.nodes.approval import approval
from agent.nodes.executor import make_executor
from agent.nodes.planner import make_planner
from agent.nodes.recovery import make_recovery
from agent.nodes.retrieve import make_retrieve
from agent.nodes.summarizer import summarizer
from agent.nodes.validator import validator
from agent.state import AgentState, Step
from agent.tools import ToolCaller, ToolSpec
from observability.run_logger import RunLogger
from observability.timing import timed


def after_planner(state: AgentState) -> str:
    return "summarizer" if state.get("outcome") else "approval"


def after_approval(state: AgentState) -> str:
    return "executor" if state.get("approved") else "summarizer"


def after_validator(state: AgentState) -> str:
    if state.get("failure") is not None:
        return "recovery"
    plan: list[Step] = state["plan"]
    return "executor" if state["current_step"] < len(plan) else "summarizer"


def after_recovery(state: AgentState) -> str:
    return {"retry": "executor", "replan": "planner"}.get(state.get("decision") or "", "summarizer")


def build_graph(
    llm: BaseChatModel,
    tools: list[ToolSpec],
    schema_doc: str,
    call_tool: ToolCaller,
    checkpointer: BaseCheckpointSaver,
    limits: Limits,
    model: str,
    logger: RunLogger | None = None,
):
    g = StateGraph(AgentState)
    g.add_node("retrieve", timed("retrieve", make_retrieve(call_tool, logger)))
    g.add_node("planner", timed("planner", make_planner(llm, tools, schema_doc, limits, model)))
    g.add_node("approval", timed("approval", approval))
    g.add_node("executor", timed("executor", make_executor(call_tool, logger)))
    g.add_node("validator", timed("validator", validator))
    g.add_node("recovery", timed("recovery", make_recovery(limits)))
    g.add_node("summarizer", timed("summarizer", summarizer))

    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "planner")
    g.add_conditional_edges("planner", after_planner, ["approval", "summarizer"])
    g.add_conditional_edges("approval", after_approval, ["executor", "summarizer"])
    g.add_edge("executor", "validator")
    g.add_conditional_edges("validator", after_validator, ["executor", "recovery", "summarizer"])
    g.add_conditional_edges("recovery", after_recovery, ["executor", "planner", "summarizer"])
    g.add_edge("summarizer", END)
    return g.compile(checkpointer=checkpointer)


def run_config(thread_id: str, limits: Limits, run_name: str = "eventpilot-run",
               tags: list[str] | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """LangGraph counts every node run against recursion_limit (default 25). Each step
    costs executor + validator, each retry adds recovery, and each replan can rerun the
    tail, so size the limit from the budgets."""
    per_attempt = limits.max_steps * 2 * (limits.max_retries_per_step + 1)
    return {
        "configurable": {"thread_id": thread_id},
        # Used by LangSmith tracing when it's on; ignored otherwise.
        "run_name": run_name,
        "tags": tags or [],
        "metadata": {"thread_id": thread_id, **(metadata or {})},
        "recursion_limit": per_attempt * (limits.max_replans + 1) + 20,
    }
