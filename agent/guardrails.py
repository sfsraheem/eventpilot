"""Guardrails: checks enforced in code, never left to the prompt.

- validate_plan: structure, tool allow-list, argument names/types/enums, references,
  step budget, and (for replans) frozen completed steps.
- plan_diff: what a replan changed, for the person approving it.
- budget_exceeded: LLM-call and cost budgets, checked before every LLM call.
- require_approval: the executor refuses to write without an approved plan.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from agent.config import Limits
from agent.placeholders import find_references
from agent.state import AgentState, PlannedStep

# Create tools: repeating one with identical args would make a duplicate.
CREATE_TOOLS = {"create_event", "add_speaker", "add_session", "create_booth"}


class GuardrailViolation(RuntimeError):
    """Raised when code tries to do something a guardrail forbids (a bug, not a plan problem)."""


@dataclass
class PlanCheck:
    problems: list[str] = field(default_factory=list)
    hallucinated_tools: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def validate_plan(
    steps: Sequence[PlannedStep],
    tool_schemas: Mapping[str, dict[str, Any]],
    max_steps: int,
    frozen: Sequence[PlannedStep] = (),
) -> PlanCheck:
    """Check a full plan before anything runs.

    `tool_schemas` maps each allowed tool name to its MCP inputSchema.
    `frozen` are steps that already succeeded (for a replan). They must appear unchanged
    at the start of `steps`, and no new step may repeat one of them.
    """
    check = PlanCheck()

    if not steps:
        check.problems.append("plan has no steps")
    if len(steps) > max_steps:
        check.problems.append(f"plan has {len(steps)} steps; the limit is {max_steps}")

    for old, new in zip(frozen, steps):
        if (old.index, old.tool, old.args) != (new.index, new.tool, new.args):
            check.problems.append(f"step {old.index} already succeeded and cannot be changed")
    done_calls = {_call_key(s) for s in frozen if s.tool in CREATE_TOOLS}

    for position, step in enumerate(steps):
        if step.index != position:
            check.problems.append(f"step at position {position} has index {step.index}; indexes must be 0,1,2,...")
        if position >= len(frozen) and _call_key(step) in done_calls:
            check.problems.append(f"step {step.index} repeats a {step.tool} call that already succeeded")

        if step.tool not in tool_schemas:
            check.hallucinated_tools.append(step.tool)
            check.problems.append(f"step {step.index}: unknown tool '{step.tool}'")
        else:
            check.problems += _check_args(step, tool_schemas[step.tool])

        # A step may only reference steps that run before it.
        for ref in find_references(step.args) | set(step.depends_on):
            if not 0 <= ref < position:
                check.problems.append(f"step {step.index}: references step {ref}, which does not run before it")
    return check


def _check_args(step: PlannedStep, schema: dict[str, Any]) -> list[str]:
    problems = []
    known = set(schema.get("properties", {}))
    unknown = sorted(set(step.args) - known) if known else []
    if unknown:
        problems.append(f"step {step.index} ({step.tool}): unknown args {unknown}")
    # Types, enums and required args. Placeholders are strings, and "format" (uuid, date)
    # isn't enforced by default, so "$step0.id" passes where a uuid is expected.
    for err in Draft202012Validator(schema).iter_errors(step.args):
        where = ".".join(str(p) for p in err.absolute_path) or "args"
        problems.append(f"step {step.index} ({step.tool}): {where}: {err.message}")
    return problems


def _call_key(step: PlannedStep) -> tuple[str, str]:
    return step.tool, json.dumps(step.args, sort_keys=True)


def plan_diff(old: Sequence[Mapping[str, Any]], new: Sequence[PlannedStep]) -> list[str]:
    """Human-readable diff between the steps last approved and a replan's steps.

    `old` holds {"index", "tool", "args"} dicts. Steps are matched by index.
    """
    old_by_index = {o["index"]: o for o in old}
    new_by_index = {s.index: s for s in new}
    lines = []
    for i in sorted(old_by_index.keys() | new_by_index.keys()):
        o, n = old_by_index.get(i), new_by_index.get(i)
        if o and not n:
            lines.append(f"- [{i}] {o['tool']} {json.dumps(o['args'], ensure_ascii=False)}")
        elif n and not o:
            lines.append(f"+ [{i}] {n.tool} {json.dumps(n.args, ensure_ascii=False)}")
        elif o and n and o["tool"] != n.tool:
            lines.append(f"- [{i}] {o['tool']} {json.dumps(o['args'], ensure_ascii=False)}")
            lines.append(f"+ [{i}] {n.tool} {json.dumps(n.args, ensure_ascii=False)}")
        elif o and n and o["args"] != n.args:
            changes = [
                f"{k}: {json.dumps(o['args'].get(k), ensure_ascii=False)} -> {json.dumps(n.args.get(k), ensure_ascii=False)}"
                for k in sorted(o["args"].keys() | n.args.keys())
                if o["args"].get(k) != n.args.get(k)
            ]
            lines.append(f"~ [{i}] {n.tool}: " + "; ".join(changes))
    return lines


def budget_exceeded(state: AgentState, limits: Limits) -> str | None:
    """Reason to stop before the next LLM call, or None."""
    if state.get("llm_calls", 0) >= limits.max_llm_calls:
        return f"LLM call budget reached ({limits.max_llm_calls} calls)"
    if state.get("cost_usd", 0.0) >= limits.max_cost_usd:
        return f"cost budget reached (${state.get('cost_usd', 0.0):.4f} of ${limits.max_cost_usd:.2f})"
    return None


def require_approval(state: AgentState) -> None:
    """No writes before approval. The graph routing should make this unreachable;
    this is the check that holds even if routing has a bug."""
    if not state.get("approved"):
        raise GuardrailViolation("executor called without an approved plan")
