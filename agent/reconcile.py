"""Crash reconciliation: did a create that was in flight when the process died happen?

On resume, LangGraph re-runs the interrupted executor node. If the step's last
agent_actions row is still `pending`, the call may or may not have reached the API.
Calling again blindly can make a duplicate (or, for booths, a misleading 422
duplicate_booth_number for a create that actually succeeded). So we look the object up
by its natural key first, using read tools only.
"""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from agent.tools import ToolCaller


class ReconcileError(RuntimeError):
    """We couldn't tell whether the object exists (e.g. a read failed). Fail closed:
    the caller must not repeat the create."""


async def _read(call_tool: ToolCaller, tool: str, args: dict[str, Any]) -> Any:
    outcome = await call_tool(tool, args)
    if not outcome.ok:
        raise ReconcileError(f"{tool} failed during reconciliation: {outcome.error}")
    data = outcome.data or {}
    return data.get("items", data)


def _instant(value: str, tz_name: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt.replace(tzinfo=ZoneInfo(tz_name)) if dt.tzinfo is None else dt


async def find_existing(tool: str, args: dict[str, Any], call_tool: ToolCaller,
                        since: datetime) -> dict[str, Any] | None:
    """The object `tool(args)` would have created, if it already exists; else None.

    Natural keys:
      create_booth  -> booth_number (unique per event, so this is exact)
      add_session   -> room + start instant (the overlap rule allows only one)
      add_speaker   -> full_name
      create_event  -> name + dates, created at or after the pending row (`since`), so an
                       older event with the same name is never mistaken for ours
    Other tools are reads: nothing to reconcile.
    """
    event_id = args.get("event_id")
    if tool == "create_booth":
        booths = await _read(call_tool, "list_booths", {"event_id": event_id})
        return next((b for b in booths if b["booth_number"] == args["booth_number"]), None)

    if tool == "add_speaker":
        speakers = await _read(call_tool, "list_speakers", {"event_id": event_id})
        name = args["full_name"].strip().casefold()
        return next((s for s in speakers if s["full_name"].strip().casefold() == name), None)

    if tool == "add_session":
        event = await _read(call_tool, "get_event", {"event_id": event_id})
        sessions = await _read(call_tool, "list_sessions", {"event_id": event_id})
        start = _instant(args["starts_at"], event["timezone"])
        room = args["room"].strip().casefold()
        return next((s for s in sessions if s["room"].strip().casefold() == room
                     and _instant(s["starts_at"], event["timezone"]) == start), None)

    if tool == "create_event":
        events = await _read(call_tool, "list_events", {})
        return next((e for e in events if e["name"] == args["name"]
                     and e["start_date"] == args["start_date"] and e["end_date"] == args["end_date"]
                     and datetime.fromisoformat(e["created_at"]) >= since), None)

    return None
