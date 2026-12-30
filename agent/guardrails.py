"""Guardrails: checks enforced in code, never left to the prompt.

- validate_plan: structure, tool allow-list, argument names/types/enums, references,
  step budget, and (for replans) frozen completed steps.
- plan_diff: what a replan changed, for the person approving it.
- budget_exceeded: LLM-call and cost budgets, checked before every LLM call.
- request_count_problems: "3 sessions" in the request against the sessions planned.
- silent_drop_problems: a replan that quietly creates less than the steps it replaces.
- infeasible_outcome: when a plan that leaves something out must stop the run.
- require_approval: the executor refuses to write without an approved plan.
"""

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from agent.config import Limits
from agent.placeholders import find_references
from agent.state import AgentState, Outcome, PlannedStep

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
    has_dropped: bool = False,
) -> PlanCheck:
    """Check a full plan before anything runs.

    `tool_schemas` maps each allowed tool name to its MCP inputSchema.
    `frozen` are steps that already succeeded (for a replan). They must appear unchanged
    at the start of `steps`, and no new step may repeat one of them.
    `has_dropped`: this plan lists something it leaves out, the only valid reason for
    having no steps to run.
    """
    check = PlanCheck()

    if len(steps) <= len(frozen) and not has_dropped:
        check.problems.append("plan has no steps; if nothing can be done, list why in dropped_requirements")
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


# ---------------------------------------------------------------- requirements left out
_NUMBER_WORDS = {w: n for n, w in enumerate(
    "two three four five six seven eight nine ten eleven twelve".split(), start=2)}
_COUNTED = {"sessions": "add_session", "speakers": "add_speaker", "booths": "create_booth"}
# "<number> <known modifiers> <plural noun>", e.g. "3 one-hour sessions", "10 sponsor booths".
# Only listed modifiers are allowed in between, so "3 speakers and sessions" isn't "3 sessions".
_COUNT = re.compile(
    r"(?<![\w.,:/$#–-])(?P<n>\d{1,3}|" + "|".join(_NUMBER_WORDS) + r")\s+"
    r"(?:(?:\w+-(?:hour|minute|min)|sponsor|gold|silver|bronze|keynote|breakout|separate)\s+)*"
    r"(?P<noun>sessions|speakers|booths)\b", re.I)
# The word right before the number makes it a limit, a range, a label or something that exists.
_VAGUE_BEFORE = re.compile(
    r"\b(?:about|around|roughly|approximately|approx|maybe|perhaps|some|to|or|most|least|than|as|max|maximum|"
    r"minimum|under|over|top|the|these|those|all|of|first|last|other|its|has|have|had|"
    r"day|room|hall|track|stage|part|level|number|between \w+ and)\W*$", re.I)
_VAGUE_CLAUSE = re.compile(
    r"\b(?:already|existing|not|don't|dont|without|delete|remove|cancel|instead|or|per|each|every|daily|a day|"
    r"optional|optionally|possible|possibly|ideally|maximum|max|at most|at least)\b", re.I)


def request_count_problems(request: str, steps: Sequence[PlannedStep]) -> list[str]:
    """Clear counts in the request ("3 sessions") that the plan falls short of.

    A backstop for a model that doesn't report its own omissions. A false alarm costs a
    planner call and can fail a good run, so anything ambiguous is skipped: hedges,
    limits, ranges, "per day", things that already exist, quoted names, and a noun
    counted more than once. Only "fewer than asked" is a problem.
    """
    text = re.sub(r"[\"“][^\"“”]*[\"”]", " ", request.replace("’", "'"))
    matches = list(_COUNT.finditer(text))
    mentions = Counter(m["noun"].lower() for m in matches)
    planned = Counter(s.tool for s in steps)
    problems = []
    for m in matches:
        noun, tool = m["noun"], _COUNTED[m["noun"].lower()]
        before = re.split(r"[.;,\n]", text[:m.start()])[-1]
        after = re.split(r"[.;,\n]", text[m.end():])[0]
        if (mentions[noun.lower()] > 1
                or noun != noun.lower()                       # "Top 10 Speakers": probably a name
                or _VAGUE_BEFORE.search(before)
                or _VAGUE_CLAUSE.search(before) or _VAGUE_CLAUSE.search(after)
                # Speakers of an event that already exists may be reused, not created.
                or (tool == "add_speaker" and not planned["create_event"])):
            continue
        wanted = int(m["n"]) if m["n"].isdigit() else _NUMBER_WORDS[m["n"].lower()]
        if planned[tool] < wanted:
            problems.append(f"the request asks for {wanted} {noun} but the plan creates {planned[tool]}: add the "
                            "missing steps, or list what you left out in dropped_requirements")
    return problems


def silent_drop_problems(old_tail: Sequence[PlannedStep], new_steps: Sequence[PlannedStep]) -> list[str]:
    """For a replan that lists nothing new as dropped: it must still create as many
    objects of each kind as the steps it replaces."""
    old = Counter(s.tool for s in old_tail if s.tool in CREATE_TOOLS)
    new = Counter(s.tool for s in new_steps)
    return [f"the replaced steps had {n} {tool} step(s) but the new ones have {new[tool]}: keep them, "
            "or list what you left out in dropped_requirements"
            for tool, n in old.items() if new[tool] < n]


def infeasible_outcome(policy: str, newly_dropped: Sequence[Any], new_steps: Sequence[PlannedStep],
                       done: Sequence[PlannedStep]) -> Outcome | None:
    """How the run ends if this plan must not go on, or None to continue to approval.

    - "auto": nobody agreed to an omission, so any new one stops the run.
    - "human": the person decides at approval, unless there is nothing left to run.
    Objects this run already created are kept and make it "partial".
    """
    if not newly_dropped or (policy != "auto" and new_steps):
        return None
    return "partial" if any(s.tool in CREATE_TOOLS for s in done) else "rejected_infeasible"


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
    if state.get("approval_policy") == "auto" and state.get("dropped_requirements"):
        raise GuardrailViolation("executor called under auto approval for a plan that leaves something out")
