from collections import Counter
from typing import Any

from agent.state import AgentState, Step


def summarizer(state: AgentState) -> dict[str, Any]:
    """Human-readable summary built from state by code, not by an LLM.

    It runs after untrusted tool output, so a template can't be prompt-injected; it is
    also free and testable.
    """
    plan: list[Step] = state.get("plan") or []
    outcome = state.get("outcome") or ("completed" if plan and all(s.status == "done" for s in plan) else "failed")
    dropped = state.get("dropped_requirements") or []
    if dropped and outcome == "completed":
        outcome = "partial"  # all planned steps finished, but the plan wasn't the whole request
    created = Counter(s.tool for s in plan if s.status == "done")
    labels = {"create_event": "event", "add_speaker": "speaker", "add_session": "session", "create_booth": "booth"}

    lines = [f"Outcome: {outcome}"]
    made = [f"{n} {labels.get(t, t)}{'s' if n > 1 else ''}" for t, n in created.items() if t in labels]
    lines.append("Created: " + (", ".join(made) if made else "nothing"))
    if event_id := state.get("created_ids", {}).get("event_id"):
        lines.append(f"Event id: {event_id}")
    if state.get("error"):
        lines.append(f"Stopped because: {state['error']}")
    if dropped:
        lines.append("Left out:")
        lines += [f"  - {d['requirement']} ({d['reason_code']}): {d['detail']}" for d in dropped]
    for f in state.get("failures", []):
        lines.append(f"  step {f['step_index']} {f['tool']}: {f['code']} ({f['kind']})")
    if skipped := [s.index for s in plan if s.status == "skipped"]:
        lines.append(f"Not run: steps {skipped}")
    lines.append(f"Retries: {state.get('retries', 0)}, replans: {state.get('replans', 0)}, "
                 f"LLM calls: {state.get('llm_calls', 0)}, cost: ${state.get('cost_usd', 0.0):.4f}")
    if state.get("assumptions"):
        lines.append("Assumptions:")
        lines += [f"  - {a}" for a in state["assumptions"]]
    if outcome == "failed" and created:
        lines.append("Some objects were created before the failure. Rollback can remove them (Milestone 4b).")
    if outcome == "partial" and state.get("error") and created:
        lines.append("Objects created before the run stopped were kept. Rollback can remove them.")
    return {"outcome": outcome, "summary": "\n".join(lines)}
