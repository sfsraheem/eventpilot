from typing import Any

from agent.state import AgentState, Failure, FailureKind, Step

CREATE_TOOLS = {"create_event", "add_speaker", "add_session", "create_booth"}

# Fields whose value in the result must match what we sent (the API normalises
# whitespace, so compare stripped strings). Datetimes are left out: the API returns
# them converted to UTC, so string equality would be wrong.
ECHOED_FIELDS = ("name", "title", "room", "full_name", "sponsor_name", "tier", "booth_number",
                 "start_date", "end_date", "timezone")

# Typed request fields that are safe to show the replanner as facts.
FACT_FIELDS = ("room", "starts_at", "ends_at", "booth_number", "tier", "start_date", "end_date",
               "timezone", "speaker_id", "event_id")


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


def check_result(tool: str, args: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """Did the call do what we intended? Returns mismatches (empty = fine)."""
    problems = []
    if tool in CREATE_TOOLS and not data.get("id"):
        problems.append("result has no id")
    for field in ECHOED_FIELDS:
        if field in args and field in data and str(args[field]).strip() != str(data[field]).strip():
            problems.append(f"{field}: sent {args[field]!r}, got {data[field]!r}")
    return problems


def classify(error: dict[str, Any]) -> FailureKind:
    """Map an error envelope to a failure kind. Recovery branches on this, not on text."""
    status, code = int(error.get("status", 0)), error.get("error", "")
    if status >= 500 or code == "api_unreachable":
        return "transient"  # may succeed if repeated unchanged
    if code in ("invalid_tool_call", "unresolved_placeholder"):
        return "invalid"    # the plan built a bad call
    return "rule"           # 4xx business-rule / not-found: same call fails the same way


def validator(state: AgentState) -> dict[str, Any]:
    """Judge the executor's last call: mark the step done, or record a Failure."""
    call = state["last_call"]
    assert call is not None
    plan: list[Step] = [s.model_copy(deep=True) for s in state["plan"]]
    step = plan[call["step_index"]]
    facts = {k: call["args"][k] for k in FACT_FIELDS if k in call["args"]}

    if call["ok"]:
        mismatches = check_result(step.tool, call["args"], call["data"] or {})
        if not mismatches:
            step.status, step.result, step.error = "done", call["data"], None
            created_ids = dict(state.get("created_ids", {}))
            key = created_key(step.tool, call["args"], call["data"] or {})
            if key and (call["data"] or {}).get("id"):
                created_ids[key] = call["data"]["id"]
            return {"plan": plan, "created_ids": created_ids, "current_step": call["step_index"] + 1,
                    "failure": None, "last_call": None}
        failure = Failure(step_index=step.index, tool=step.tool, kind="mismatch", code="result_mismatch",
                          status=200, detail="; ".join(mismatches), facts=facts)
    else:
        err = call["error"] or {}
        failure = Failure(step_index=step.index, tool=step.tool, kind=classify(err),
                          code=str(err.get("error", "unknown")), status=int(err.get("status", 0)),
                          detail=str(err.get("detail", ""))[:1000], facts=facts)

    step.status, step.error = "failed", f"{failure.code}: {failure.detail}"
    return {"plan": plan, "failure": failure, "last_call": None}
