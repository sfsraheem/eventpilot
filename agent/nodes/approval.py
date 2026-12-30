from typing import Any

from langgraph.types import interrupt

from agent.guardrails import plan_diff
from agent.state import AgentState, Step


def _tail(plan: list[Step], start: int) -> list[Step]:
    return plan[start:]


async def approval(state: AgentState) -> dict[str, Any]:
    """Human-in-the-loop gate. Approval belongs to a specific plan, not to a run.

    - policy "auto" (eval runner only): approve and record it.
    - policy "human": pause with interrupt(). The first plan is shown in full; a replan
      is shown as a diff against the steps last approved. Resume with
      Command(resume={"action": "approve"}) or {"action": "reject", "reason": "..."}.
    """
    plan: list[Step] = state["plan"]
    start = state.get("current_step", 0)
    remaining = _tail(plan, start)
    previous = state.get("approved_tail")
    is_replan = previous is not None

    if state.get("approval_policy", "human") == "auto":
        decision: dict[str, Any] = {"action": "approve"}
    else:
        decision = interrupt({
            "kind": "replan" if is_replan else "plan",
            "steps": [{"index": s.index, "tool": s.tool, "args": s.args} for s in remaining],
            "diff": plan_diff([p for p in previous if p["index"] >= start], remaining) if is_replan else None,
            "assumptions": state.get("assumptions", []),
            # Everything left out so far: approving the plan means accepting these omissions.
            "dropped_requirements": state.get("dropped_requirements", []),
        })

    if decision.get("action") == "approve":
        return {
            "approved": True,
            "approved_tail": [{"index": s.index, "tool": s.tool, "args": s.args} for s in remaining],
        }
    reason = decision.get("reason") or "no reason given"
    return {
        "approved": False,
        "outcome": "rejected",
        "error": f"{'replan' if is_replan else 'plan'} rejected: {reason}",
        "plan": [*plan[:start], *(s.model_copy(update={"status": "skipped"}) for s in remaining)],
    }
