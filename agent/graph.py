"""Milestone 3 graph:  START -> planner -> gate -> executor (loop) -> END

`gate` is where Milestone 4's interrupt()-based approval goes. Here it calls an
optional `confirm` callback (the CLI asks y/N; tests pass None = auto-approve).
"""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from agent.nodes.executor import make_executor
from agent.nodes.planner import make_planner
from agent.state import AgentState, Step
from agent.tools import ToolCaller, ToolSpec
from observability.run_logger import RunLogger

Confirm = Callable[[AgentState], Awaitable[bool]]


def make_gate(confirm: Confirm | None):
    async def gate(state: AgentState) -> dict[str, Any]:
        approved = True if confirm is None else await confirm(state)
        if approved:
            return {"approved": True}
        return {"approved": False, "error": "plan rejected by user",
                "plan": [s.model_copy(update={"status": "skipped"}) for s in state["plan"]]}

    return gate


def after_planner(state: AgentState) -> str:
    return END if state.get("error") or not state.get("plan") else "gate"


def after_gate(state: AgentState) -> str:
    return "executor" if state.get("approved") else END


def after_executor(state: AgentState) -> str:
    plan: list[Step] = state["plan"]
    if any(s.status == "failed" for s in plan):
        return END
    return "executor" if state["current_step"] < len(plan) else END


def build_graph(
    llm: BaseChatModel,
    tools: list[ToolSpec],
    schema_doc: str,
    call_tool: ToolCaller,
    logger: RunLogger | None = None,
    confirm: Confirm | None = None,
    max_steps: int = 60,
):
    g = StateGraph(AgentState)
    g.add_node("planner", make_planner(llm, tools, schema_doc, max_steps))
    g.add_node("gate", make_gate(confirm))
    g.add_node("executor", make_executor(call_tool, logger))
    g.add_edge(START, "planner")
    g.add_conditional_edges("planner", after_planner, ["gate", END])
    g.add_conditional_edges("gate", after_gate, ["executor", END])
    g.add_conditional_edges("executor", after_executor, ["executor", END])
    return g.compile()


def recursion_limit(max_steps: int) -> int:
    """LangGraph counts every node run; the default limit (25) is too low for long plans."""
    return max_steps + 10
