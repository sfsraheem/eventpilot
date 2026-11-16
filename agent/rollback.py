"""Rollback: delete what a run created, newest first. Deterministic code, no LLM.

Flow (agent/run.py):
    targets = rollback_targets(session_factory, run_id)     # from agent_actions
    person approves the list
    MCP session in "rollback" mode (the only mode with delete tools)
    report = await rollback(targets, logged(call_tool, logger, run_id))
"""

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from agent.tools import ToolCaller, ToolOutcome
from app.models import AgentAction
from observability.run_logger import RunLogger

# target_type -> (delete tool, its id argument)
DELETE_TOOLS: dict[str, tuple[str, str]] = {
    "session": ("delete_session", "session_id"),
    "booth": ("delete_booth", "booth_id"),
    "speaker": ("delete_speaker", "speaker_id"),
    "event": ("delete_event", "event_id"),
}

ROLLBACK_STEP_INDEX = -1  # step_index used for rollback rows in agent_actions


@dataclass(frozen=True)
class RollbackTarget:
    seq: int          # the create's position in agent_actions (higher = newer)
    target_type: str  # "session" | "booth" | "speaker" | "event"
    target_id: str


@dataclass
class RollbackReport:
    deleted: list[RollbackTarget] = field(default_factory=list)
    already_gone: list[RollbackTarget] = field(default_factory=list)            # 404: nothing to do
    kept: list[tuple[RollbackTarget, str]] = field(default_factory=list)        # 409: still in use
    failed: list[tuple[RollbackTarget, str]] = field(default_factory=list)      # anything else

    @property
    def complete(self) -> bool:
        """True when nothing this run created is left behind."""
        return not self.kept and not self.failed


def rollback_targets(session_factory: sessionmaker, run_id: str) -> list[RollbackTarget]:
    """Everything this run successfully created, newest first (the agreed query)."""
    with session_factory() as db:
        rows = db.scalars(select(AgentAction).where(
            AgentAction.run_id == uuid.UUID(run_id),
            AgentAction.status == "ok",
            AgentAction.target_id.is_not(None),
        ).order_by(AgentAction.seq.desc())).all()
    return [RollbackTarget(r.seq, r.target_type, str(r.target_id)) for r in rows if r.target_type]


def logged(call_tool: ToolCaller, logger: RunLogger, run_id: str) -> ToolCaller:
    """Wrap a tool caller so every rollback call is written to agent_actions too."""
    async def call(name: str, args: dict[str, Any]) -> ToolOutcome:
        seq = logger.begin_action(run_id, ROLLBACK_STEP_INDEX, name, args)
        outcome = await call_tool(name, args)
        logger.complete_action(run_id, seq, outcome.ok, outcome.data if outcome.ok else outcome.error,
                               None if outcome.ok else str(outcome.error))
        return outcome
    return call


async def rollback(targets: list[RollbackTarget], call_tool: ToolCaller) -> RollbackReport:
    """Delete each target, newest first, and report what happened.  ── [YOU WRITE] ──

    Args:
        targets:   what to delete. Don't assume they arrive sorted.
        call_tool: an MCP tool caller in "rollback" mode, returning ToolOutcome
                   (ok + data, or ok=False + error {"error", "detail", "status"}).

    Rules:
      1. Process targets in DESCENDING `seq` order (newest first), so children
         (sessions, booths) go before speakers, and speakers before the event.
      2. Use DELETE_TOOLS to pick the tool and argument name for each target_type.
         An unknown target_type goes into `failed` (with a reason) and the loop continues.
      3. Sort each outcome into the report:
           ok                -> deleted
           error status 404  -> already_gone   (someone deleted it already: fine)
           error status 409  -> kept           (still in use by something this run didn't
                                                create, e.g. a hand-added session; keep it
                                                and say why, using the error's "detail")
           any other error   -> failed         (reason: the error code and detail)
      4. NEVER raise. If call_tool raises an exception, record the target in `failed`
         with the exception text and carry on with the rest. One bad delete must not
         stop the others.

    Tests: tests/test_rollback.py  ->  uv run pytest tests/test_rollback.py
    """
    report = RollbackReport()
    for target in sorted(targets, key=lambda t: t.seq, reverse=True):
        if target.target_type not in DELETE_TOOLS:
            report.failed.append((target, f"no delete tool for target type '{target.target_type}'"))
            continue
        tool, id_arg = DELETE_TOOLS[target.target_type]

        try:
            outcome = await call_tool(tool, {id_arg: target.target_id})
        except Exception as exc:  # one bad delete must not stop the others
            report.failed.append((target, f"{tool} raised {type(exc).__name__}: {exc}"))
            continue

        if outcome.ok:
            report.deleted.append(target)
            continue
        error = outcome.error or {}
        status = error.get("status")
        if status == 404:
            report.already_gone.append(target)
        elif status == 409:
            report.kept.append((target, error.get("detail") or error.get("error", "still in use")))
        else:
            report.failed.append((target, f"{error.get('error', 'unknown_error')}: {error.get('detail', '')}"))
    return report
