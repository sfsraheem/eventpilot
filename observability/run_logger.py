"""Writes agent_runs / agent_actions. This is the audit trail rollback relies on.

The agent writes these rows directly (they are observability data, not event data;
event data only ever goes through MCP -> API).
"""

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.models import AgentAction, AgentRun

# Which object a successful write tool creates (for rollback targets).
CREATES: dict[str, str] = {
    "create_event": "event",
    "add_speaker": "speaker",
    "add_session": "session",
    "create_booth": "booth",
}


class RunLogger:
    def __init__(self, session_factory: sessionmaker) -> None:
        self._sessions = session_factory

    def start_run(self, thread_id: str, request: str, approval_policy: str = "human") -> str:
        with self._sessions() as db, db.begin():
            run = AgentRun(thread_id=thread_id, request_text=request, status="running",
                           approval_policy=approval_policy)
            db.add(run)
        return str(run.id)

    def log_action(
        self,
        run_id: str,
        step_index: int,
        tool: str,
        args: dict[str, Any],
        ok: bool,
        result: dict[str, Any] | None,
        error_message: str | None = None,
    ) -> int:
        """Record one tool call and return its seq. Committed before returning, so a
        crash right after a write can't lose the record of it."""
        target_type = CREATES.get(tool) if ok else None
        target_id = (result or {}).get("id") if target_type else None
        with self._sessions() as db, db.begin():
            # Lock the run row so concurrent writers can't pick the same seq.
            db.get(AgentRun, uuid.UUID(run_id), with_for_update=True)
            last = db.scalar(select(func.max(AgentAction.seq)).where(AgentAction.run_id == uuid.UUID(run_id)))
            seq = (last or 0) + 1
            db.add(AgentAction(
                run_id=uuid.UUID(run_id),
                seq=seq,
                step_index=step_index,
                tool_name=tool,
                args_json=args,
                result_json=result,
                status="ok" if ok else "error",
                error_message=error_message,
                target_type=target_type,
                target_id=uuid.UUID(target_id) if target_id else None,
            ))
        return seq

    def finish_run(self, run_id: str, state: dict[str, Any], started: datetime) -> None:
        plan = state.get("plan") or []
        failed = sum(1 for s in plan if s.status == "failed")
        outcome = state.get("outcome") or "failed"
        now = datetime.now(timezone.utc)
        with self._sessions() as db, db.begin():
            run = db.get(AgentRun, uuid.UUID(run_id))
            assert run is not None
            run.status = outcome  # completed | failed | rejected | aborted
            run.success = outcome == "completed"
            run.plan_json = [s.model_dump() for s in plan]
            run.total_steps = len(plan)
            run.failed_steps = failed
            run.hallucinated_tools = state.get("hallucinated_tools", 0)
            run.retries = state.get("retries", 0)
            run.replans = state.get("replans", 0)
            run.cost_usd = state.get("cost_usd", 0.0)
            run.input_tokens = state.get("input_tokens", 0)
            run.output_tokens = state.get("output_tokens", 0)
            run.latency_ms = int((now - started).total_seconds() * 1000)
            run.final_summary = state.get("summary") or state.get("error")
            run.finished_at = now
