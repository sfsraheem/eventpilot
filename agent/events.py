"""Turn LangGraph stream chunks into the events the UI shows (SPEC §10).

The graph is streamed with stream_mode=["tasks", "updates", "custom"]:
  tasks   -> a dict per node start ({"name", "triggers", ...}) and finish ({"result", ...})
  updates -> {node_name: state_update} or {"__interrupt__": (Interrupt, ...)}
  custom  -> whatever a node wrote with get_stream_writer() (the executor's tool_called)

Event types: node_started, retrieved, plan_ready, awaiting_approval, tool_called,
step_result, retrying, replanning, completed, failed (+ snapshot, sent by the runner).
"failed" means "ended without doing everything asked"; data.outcome says how: partial,
rejected_infeasible, rejected, failed or aborted ("error" if the run crashed).

Event data comes from typed state fields. Free text (titles, summaries, error detail)
is passed through as plain strings; the UI must render it as text, never as HTML.
"""

from typing import Any

from agent.state import Failure, Step

EVENT_TYPES = (
    "snapshot", "node_started", "retrieved", "plan_ready", "awaiting_approval", "tool_called",
    "step_result", "retrying", "replanning", "completed", "failed",
)


def _step(s: Step) -> dict[str, Any]:
    return {"index": s.index, "tool": s.tool, "args": s.args, "status": s.status}


def to_events(mode: str, chunk: Any) -> list[dict[str, Any]]:
    """Map one stream chunk to zero or more {"type", "data"} events."""
    if mode == "tasks":
        # Start events carry "triggers"; finish events carry "result" (ignored).
        return [{"type": "node_started", "data": {"node": chunk["name"]}}] if "triggers" in chunk else []
    if mode == "custom":
        return [chunk] if isinstance(chunk, dict) and chunk.get("type") in EVENT_TYPES else []
    if mode != "updates":
        return []

    events: list[dict[str, Any]] = []
    for node, update in chunk.items():
        if node == "__interrupt__":
            payload = update[0].value
            events.append({"type": "awaiting_approval", "data": payload})
        elif not isinstance(update, dict):
            continue
        elif node == "retrieve":
            events.append({"type": "retrieved", "data": {
                "chunks": len(update.get("context") or []), "error": update.get("retrieval_error")}})
        elif node == "planner" and update.get("plan") and not update.get("outcome"):
            events.append({"type": "plan_ready", "data": {
                "kind": "replan" if update.get("current_step", 0) > 0 or update.get("replans", 0) > 0 else "plan",
                "steps": [_step(s) for s in update["plan"]],
                "assumptions": update.get("assumptions", []),
                "dropped_requirements": update.get("dropped_requirements", []),
                "llm_calls": update.get("llm_calls"), "cost_usd": update.get("cost_usd")}})
        elif node == "validator":
            events.append(_step_result(update))
        elif node == "recovery":
            failures = update.get("failures") or []
            last = failures[-1] if failures else {}
            if update.get("decision") == "retry":
                step = next((s for s in update["plan"] if s.index == last.get("step_index")), None)
                events.append({"type": "retrying", "data": {
                    "step_index": last.get("step_index"), "code": last.get("code"),
                    "attempt": (step.attempts + 1) if step else None}})
            elif update.get("decision") == "replan":
                events.append({"type": "replanning", "data": {
                    "step_index": last.get("step_index"), "code": last.get("code"), "replans": update.get("replans")}})
        elif node == "summarizer":
            outcome = update.get("outcome")
            events.append({"type": "completed" if outcome == "completed" else "failed",
                           "data": {"outcome": outcome, "summary": update.get("summary")}})
    return events


def _step_result(update: dict[str, Any]) -> dict[str, Any]:
    failure: Failure | None = update.get("failure")
    plan: list[Step] = update.get("plan") or []
    if failure is not None:
        return {"type": "step_result", "data": {
            "step_index": failure.step_index, "tool": failure.tool, "status": "failed",
            "code": failure.code, "kind": failure.kind, "detail": failure.detail[:300]}}
    index = update.get("current_step", 1) - 1
    step = next((s for s in plan if s.index == index), None)
    return {"type": "step_result", "data": {
        "step_index": index, "tool": step.tool if step else None, "status": "done",
        "id": (step.result or {}).get("id") if step else None}}


def emit(event: dict[str, Any]) -> None:
    """Send a custom event to the stream. Does nothing when a node runs outside a graph
    (unit tests call nodes directly; get_stream_writer() raises there)."""
    from langgraph.config import get_stream_writer

    try:
        writer = get_stream_writer()
    except RuntimeError:
        return
    writer(event)
