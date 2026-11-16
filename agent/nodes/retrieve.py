import asyncio
from typing import Any

from agent.state import AgentState
from agent.tools import ToolCaller
from observability.run_logger import RunLogger

RETRIEVE_STEP_INDEX = -2  # step_index for the retrieval call in agent_actions


def make_retrieve(call_tool: ToolCaller, logger: RunLogger | None = None, k: int = 5,
                  expand_budget_tokens: int = 3000):
    """Retrieve node: semantic search over uploaded documents with the user's request.

    It goes through the MCP `search_documents` tool like any other data access. A
    failed search doesn't stop the run: the planner is told retrieval failed, so it
    doesn't silently plan as if no brief existed.
    """

    async def retrieve(state: AgentState) -> dict[str, Any]:
        # Small-to-big: a short brief comes back whole (see rag/retrieve.py for why).
        args = {"query": state["request"], "k": k, "expand_budget_tokens": expand_budget_tokens}
        outcome = await call_tool("search_documents", args)
        if logger is not None and state.get("run_id"):
            await asyncio.to_thread(logger.log_action, state["run_id"], RETRIEVE_STEP_INDEX, "search_documents", args, outcome.ok,
                              outcome.data if outcome.ok else outcome.error)
        if not outcome.ok:
            return {"context": [], "retrieval_error": f"{(outcome.error or {}).get('error', 'error')}"}
        hits = (outcome.data or {}).get("items", [])
        return {"context": [f"[{h['filename']} #{h['chunk_index']}] {h['content']}" for h in hits],
                "retrieval_error": None}

    return retrieve
