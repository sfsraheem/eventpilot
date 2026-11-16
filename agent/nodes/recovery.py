import asyncio
from typing import Any

from agent.config import Limits
from agent.state import AgentState, Step


def make_recovery(limits: Limits):
    """Decide what to do about a failed step:

    - retry:   transient error (5xx, API unreachable), up to max_retries_per_step.
               Same step, same args, no planner and no new approval.
    - replan:  rule or invalid-call error (422/404/bad args), up to max_replans.
               The planner rewrites the steps from the failed one on.
    - give up: limits reached, or a result mismatch (the write happened but isn't what we
               asked for; another write won't fix it). Remaining steps are skipped.
    """

    async def recovery(state: AgentState) -> dict[str, Any]:
        failure = state["failure"]
        assert failure is not None
        plan: list[Step] = [s.model_copy(deep=True) for s in state["plan"]]
        step = plan[failure.step_index]
        failures = [*state.get("failures", []), failure.model_dump()]

        if failure.kind == "transient" and step.attempts <= limits.max_retries_per_step:
            await asyncio.sleep(limits.retry_backoff_s * step.attempts)
            step.status, step.error = "pending", None
            return {"plan": plan, "failures": failures, "retries": state.get("retries", 0) + 1,
                    "failure": None, "decision": "retry"}

        if failure.kind in ("rule", "invalid") and state.get("replans", 0) < limits.max_replans:
            return {"plan": plan, "failures": failures, "replans": state.get("replans", 0) + 1,
                    "replan_from": failure.step_index, "decision": "replan"}

        reason = {
            "transient": f"step {step.index} kept failing with a temporary error after {step.attempts} attempts",
            "mismatch": f"step {step.index} wrote something different from what was planned",
        }.get(failure.kind, f"step {step.index} still failing after {state.get('replans', 0)} replans")
        for later in plan[failure.step_index + 1:]:
            if later.status == "pending":
                later.status = "skipped"
        return {"plan": plan, "failures": failures, "outcome": "failed",
                "error": f"gave up: {reason} ({failure.code})", "decision": "give_up"}

    return recovery
