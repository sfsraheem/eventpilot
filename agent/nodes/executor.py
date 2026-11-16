import json
from typing import Any

from agent.placeholders import PlaceholderError, resolve_placeholders
from agent.state import AgentState, Step
from agent.tools import ToolCaller, ToolOutcome
from observability.run_logger import RunLogger


def created_key(tool: str, args: dict[str, Any], result: dict[str, Any]) -> str | None:
    """Readable key for created_ids, e.g. "speaker:Ali Khan"."""
    match tool:
        case "create_event":
            return "event_id"
        case "add_speaker":
            return f"speaker:{result.get('full_name', args.get('full_name'))}"
        case "add_session":
            return f"session:{result.get('title', args.get('title'))}"
        case "create_booth":
            return f"booth:{result.get('booth_number', args.get('booth_number'))}"
    return None


def make_executor(call_tool: ToolCaller, logger: RunLogger | None = None):
    """Executor node: runs ONE step (plan[current_step]) and records it."""

    async def executor(state: AgentState) -> dict[str, Any]:
        # Copy steps: never mutate objects that belong to the previous state.
        plan: list[Step] = [s.model_copy(deep=True) for s in state["plan"]]
        index = state["current_step"]
        step = plan[index]
        step.attempts += 1
        results = {s.index: s.result for s in plan if s.status == "done" and s.result is not None}

        try:
            args = resolve_placeholders(step.args, results)
        except PlaceholderError as exc:
            # Nothing was called, so there is nothing to audit; the step just fails.
            outcome = ToolOutcome(ok=False, error={"error": "unresolved_placeholder", "detail": str(exc), "status": 400})
        else:
            outcome = await call_tool(step.tool, args)
            if logger is not None and state.get("run_id"):
                logger.log_action(
                    state["run_id"], step.index, step.tool, args, outcome.ok,
                    outcome.data if outcome.ok else outcome.error,
                    None if outcome.ok else json.dumps(outcome.error),
                )

        created_ids = dict(state.get("created_ids", {}))
        if outcome.ok:
            step.status, step.result = "done", outcome.data
            key = created_key(step.tool, step.args, outcome.data or {})
            if key and outcome.data and "id" in outcome.data:
                created_ids[key] = outcome.data["id"]
        else:
            step.status, step.error = "failed", json.dumps(outcome.error)
            # No recovery yet (Milestone 4): stop, and say what didn't run.
            for later in plan[index + 1:]:
                later.status = "skipped"

        return {"plan": plan, "current_step": index + 1, "created_ids": created_ids}

    return executor
