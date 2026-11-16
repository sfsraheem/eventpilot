"""Plan checks that run before anything is executed.

Milestone 3 covers structural checks. Approval gating, argument schemas, budgets and
rollback arrive in Milestone 4.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent.placeholders import find_references
from agent.state import PlannedStep


@dataclass
class PlanCheck:
    problems: list[str] = field(default_factory=list)
    hallucinated_tools: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def validate_plan(
    steps: list[PlannedStep], tool_schemas: Mapping[str, dict[str, Any]], max_steps: int
) -> PlanCheck:
    """`tool_schemas` maps each allowed tool name to its MCP inputSchema."""
    check = PlanCheck()

    if not steps:
        check.problems.append("plan has no steps")
    if len(steps) > max_steps:
        check.problems.append(f"plan has {len(steps)} steps; the limit is {max_steps}")

    for position, step in enumerate(steps):
        if step.index != position:
            check.problems.append(f"step at position {position} has index {step.index}; indexes must be 0,1,2,...")
        if step.tool not in tool_schemas:
            check.hallucinated_tools.append(step.tool)
            check.problems.append(f"step {step.index}: unknown tool '{step.tool}'")
        else:
            schema = tool_schemas[step.tool]
            known = set(schema.get("properties", {}))
            missing = [a for a in schema.get("required", []) if a not in step.args]
            unknown = sorted(set(step.args) - known) if known else []
            if missing:
                check.problems.append(f"step {step.index} ({step.tool}): missing required args {missing}")
            if unknown:
                check.problems.append(f"step {step.index} ({step.tool}): unknown args {unknown}")

        # A step may only reference steps that run before it.
        for ref in find_references(step.args) | set(step.depends_on):
            if not 0 <= ref < position:
                check.problems.append(
                    f"step {step.index}: references step {ref}, which does not run before it"
                )
    return check
