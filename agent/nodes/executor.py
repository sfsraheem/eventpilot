import json
from typing import Any

from agent.guardrails import require_approval
from agent.placeholders import PlaceholderError, resolve_placeholders
from agent.state import AgentState, Step
from agent.tools import ToolCaller, ToolOutcome
from observability.run_logger import RunLogger


def make_executor(call_tool: ToolCaller, logger: RunLogger | None = None):
    """Executor node: runs ONE step (plan[current_step]) and records the raw outcome.

    It doesn't decide success: the validator does. Every real tool call is written to
    agent_actions before the node returns.
    """

    async def executor(state: AgentState) -> dict[str, Any]:
        require_approval(state)  # no writes before approval, even if routing has a bug

        plan: list[Step] = [s.model_copy(deep=True) for s in state["plan"]]
        index = state["current_step"]
        step = plan[index]
        step.attempts += 1
        results = {s.index: s.result for s in plan if s.status == "done" and s.result is not None}

        try:
            args = resolve_placeholders(step.args, results)
        except PlaceholderError as exc:
            # Nothing was called, so there is nothing to audit.
            args = step.args
            outcome = ToolOutcome(ok=False, error={"error": "unresolved_placeholder", "detail": str(exc), "status": 400})
        else:
            outcome = await call_tool(step.tool, args)
            if logger is not None and state.get("run_id"):
                logger.log_action(
                    state["run_id"], step.index, step.tool, args, outcome.ok,
                    outcome.data if outcome.ok else outcome.error,
                    None if outcome.ok else json.dumps(outcome.error),
                )

        return {
            "plan": plan,
            "last_call": {"step_index": index, "tool": step.tool, "args": args,
                          "ok": outcome.ok, "data": outcome.data, "error": outcome.error},
        }

    return executor
