import asyncio
import json
from typing import Any

from agent.events import emit
from agent.guardrails import require_approval
from agent.placeholders import PlaceholderError, resolve_placeholders
from agent.reconcile import ReconcileError, find_existing
from agent.state import AgentState, Step
from agent.tools import ToolCaller, ToolOutcome
from observability.run_logger import RunLogger


def make_executor(call_tool: ToolCaller, logger: RunLogger | None = None):
    """Executor node: runs ONE step (plan[current_step]) and records the raw outcome.

    It doesn't decide success: the validator does. Database writes for the audit log run
    in a worker thread (asyncio.to_thread) so they don't block the event loop, which
    matters now that the agent runs inside a server. With a logger, every call is
    write-ahead logged: a `pending` row is committed before the call and completed after.
    LangGraph re-runs this node after a crash, so a `pending` row left by the previous
    attempt means "the call may have happened": look the object up before calling again.
    """

    async def executor(state: AgentState) -> dict[str, Any]:
        require_approval(state)  # no writes before approval, even if routing has a bug

        plan: list[Step] = [s.model_copy(deep=True) for s in state["plan"]]
        index = state["current_step"]
        step = plan[index]
        step.attempts += 1
        results = {s.index: s.result for s in plan if s.status == "done" and s.result is not None}

        def done(args: dict[str, Any], outcome: ToolOutcome) -> dict[str, Any]:
            return {"plan": plan, "last_call": {"step_index": index, "tool": step.tool, "args": args,
                                                "ok": outcome.ok, "data": outcome.data, "error": outcome.error}}

        try:
            args = resolve_placeholders(step.args, results)
        except PlaceholderError as exc:
            # Nothing was called, so there is nothing to audit.
            return done(step.args, ToolOutcome(ok=False, error={
                "error": "unresolved_placeholder", "detail": str(exc), "status": 400}))

        run_id = state.get("run_id")
        if logger is None or not run_id:
            emit({"type": "tool_called", "data": {"step_index": step.index, "tool": step.tool, "args": args}})
            return done(args, await call_tool(step.tool, args))

        previous = await asyncio.to_thread(logger.last_action, run_id, step.index)
        if previous and previous["status"] == "pending":
            try:
                existing = await find_existing(step.tool, args, call_tool, since=previous["created_at"])
            except ReconcileError as exc:
                # Can't tell whether it exists: don't repeat the create. Transient, so
                # recovery retries this node, which reconciles again.
                return done(args, ToolOutcome(ok=False, error={
                    "error": "reconcile_failed", "detail": str(exc), "status": 503}))
            if existing is not None:
                await asyncio.to_thread(logger.complete_action, run_id, previous["seq"], True, existing,
                                       "reconciled after a crash: the call had succeeded")
                return done(args, ToolOutcome(ok=True, data=existing))
            await asyncio.to_thread(logger.complete_action, run_id, previous["seq"], False, None,
                                   "interrupted before completing; nothing was created")

        seq = await asyncio.to_thread(logger.begin_action, run_id, step.index, step.tool, args)
        emit({"type": "tool_called", "data": {"step_index": step.index, "tool": step.tool, "args": args,
                                              "attempt": step.attempts}})
        outcome = await call_tool(step.tool, args)
        await asyncio.to_thread(logger.complete_action, run_id, seq, outcome.ok, outcome.data if outcome.ok else outcome.error,
                               None if outcome.ok else json.dumps(outcome.error))
        return done(args, outcome)

    return executor
