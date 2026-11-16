import json
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from agent.guardrails import validate_plan
from agent.prompts import planner_system_prompt
from agent.state import AgentState, Plan, PlannedStep, PlanOutput, Step
from agent.tools import ToolSpec


def make_planner(llm: BaseChatModel, tools: list[ToolSpec], schema_doc: str, max_steps: int):
    """Planner node: one structured-output LLM call -> validated list[Step]."""
    # Native structured outputs (JSON schema). Forced tool calling, LangChain's default,
    # returns a 400 on Claude Sonnet 5.5.
    structured = llm.with_structured_output(PlanOutput, method="json_schema", include_raw=True)
    tool_schemas = {t.name: t.input_schema for t in tools}
    system = planner_system_prompt(tools, schema_doc)

    async def planner(state: AgentState) -> dict[str, Any]:
        out = await structured.ainvoke([SystemMessage(system), HumanMessage(state["request"])])
        usage = getattr(out["raw"], "usage_metadata", None) or {}
        updates: dict[str, Any] = {
            "input_tokens": state.get("input_tokens", 0) + usage.get("input_tokens", 0),
            "output_tokens": state.get("output_tokens", 0) + usage.get("output_tokens", 0),
            "current_step": 0,
            "created_ids": {},
        }

        output: PlanOutput | None = out["parsed"]
        if output is None:
            return updates | {"plan": [], "error": f"planner output did not match the schema: {out['parsing_error']}"}
        plan, decode_problems = decode_plan(output)

        check = validate_plan(plan.steps, tool_schemas, max_steps)
        check.problems[:0] = decode_problems
        updates |= {
            "plan": [Step(**s.model_dump()) for s in plan.steps],
            "assumptions": plan.assumptions,
            "hallucinated_tools": state.get("hallucinated_tools", 0) + len(check.hallucinated_tools),
        }
        if not check.ok:
            # Milestone 4 turns this into a replan; for now the run stops before any write.
            updates["error"] = "plan rejected: " + "; ".join(check.problems)
        return updates

    return planner


def decode_plan(output: PlanOutput) -> tuple[Plan, list[str]]:
    """Turn the LLM's args_json strings into dicts. Bad JSON becomes a plan problem."""
    steps, problems = [], []
    for s in output.steps:
        try:
            args = json.loads(s.args_json) if s.args_json.strip() else {}
            if not isinstance(args, dict):
                raise ValueError("not a JSON object")
        except ValueError as exc:
            problems.append(f"step {s.index}: args_json is not a valid JSON object ({exc})")
            args = {}
        steps.append(PlannedStep(index=s.index, tool=s.tool, args=args, depends_on=s.depends_on))
    return Plan(assumptions=output.assumptions, steps=steps), problems
