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


# Errors after which the API may still have committed the write (the request was sent).
# "api_unreachable" is NOT here: the client only uses it when the request never left.
MAYBE_WRITTEN_CODES = {"api_response_lost", "http_error"}


def may_have_written(previous: dict[str, Any]) -> bool:
    """Could the step's previous attempt have created something we haven't recorded?

    - "pending": the process died during the call (Milestone 4b crash case).
    - "error" with a lost response or a 5xx: the call was sent and may have been applied
      before the error (the "write committed, response lost" case). Retrying blindly
      would create a duplicate.
    """
    if previous["status"] == "pending":
        return True
    error = previous.get("result") or {}
    return previous["status"] == "error" and (
        error.get("error") in MAYBE_WRITTEN_CODES
        or (int(error.get("status", 0)) >= 500 and error.get("error") != "api_unreachable"))


def _why(previous: dict[str, Any]) -> str:
    if previous["status"] == "pending":
        return "process stopped during the call"
    return f"its response was lost: {(previous.get('result') or {}).get('error')}"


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
        if previous and may_have_written(previous):
            try:
                existing = await find_existing(step.tool, args, call_tool, since=previous["created_at"])
            except ReconcileError as exc:
                # Can't tell whether it exists: don't repeat the create. Transient, so
                # recovery retries this node, which reconciles again.
                return done(args, ToolOutcome(ok=False, error={
                    "error": "reconcile_failed", "detail": str(exc), "status": 503}))
            if existing is not None:
                # The earlier call did succeed: correct its row so the audit log (and rollback) see it.
                await asyncio.to_thread(logger.complete_action, run_id, previous["seq"], True, existing,
                                       f"reconciled: the call had succeeded ({_why(previous)})")
                return done(args, ToolOutcome(ok=True, data=existing))
            if previous["status"] == "pending":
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
