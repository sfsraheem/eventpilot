import json
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from agent.config import Limits
from agent.guardrails import (budget_exceeded, infeasible_outcome, request_count_problems, silent_drop_problems,
                              validate_plan)
from agent.pricing import cost_usd
from agent.prompts import initial_message, planner_system_prompt, replan_message
from agent.state import AgentState, Plan, PlannedStep, PlanOutput, Step
from agent.tools import ToolSpec


NOT_PLANNABLE = {"search_documents"}


def make_planner(llm: BaseChatModel, tools: list[ToolSpec], schema_doc: str, limits: Limits, model: str):
    """Planner node. Two modes:

    - first plan: `replan_from` is None -> plan the whole request.
    - replan: `replan_from` = index of the failed step -> keep steps before it (frozen),
      plan new steps from that index on.

    An invalid plan is sent back to the model with the problems listed. Each extra
    attempt counts as a replan. Budgets are checked before every LLM call.

    A valid plan may list `dropped_requirements`. They add up across replans, and the
    approval policy decides here, in code, whether the run may continue without them.
    """
    # Native structured outputs (JSON schema). Forced tool calling, LangChain's default,
    # returns a 400 on Claude Sonnet 5.5.
    structured = llm.with_structured_output(PlanOutput, method="json_schema", include_raw=True)
    # Retrieval happens before planning (retrieve node). In plan-then-execute a search
    # step's results could never change the plan, so the planner doesn't get the tool.
    tools = [t for t in tools if t.name not in NOT_PLANNABLE]
    tool_schemas = {t.name: t.input_schema for t in tools}
    system = planner_system_prompt(tools, schema_doc)

    async def planner(state: AgentState) -> dict[str, Any]:
        plan_before: list[Step] = state.get("plan") or []
        start = state.get("replan_from")
        frozen = plan_before[:start] if start is not None else []
        old_tail = plan_before[start:] if start is not None else []
        dropped_before: list[dict[str, Any]] = state.get("dropped_requirements") or []

        if start is None:
            messages: list[BaseMessage] = [SystemMessage(system), HumanMessage(initial_message(
                state["request"], state.get("context", []), state.get("retrieval_error")))]
        else:
            messages = [SystemMessage(system), HumanMessage(
                replan_message(state["request"], frozen, state["failure"], old_tail, dropped_before))]

        u: dict[str, Any] = {k: state.get(k, 0) for k in
                             ("llm_calls", "input_tokens", "output_tokens", "replans", "hallucinated_tools")}
        u["cost_usd"] = state.get("cost_usd", 0.0)

        while True:
            if reason := budget_exceeded(u, limits):  # type: ignore[arg-type]
                return u | {"outcome": "aborted", "error": reason}

            out = await structured.ainvoke(messages)
            usage = getattr(out["raw"], "usage_metadata", None) or {}
            tokens_in, tokens_out = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
            u["llm_calls"] += 1
            u["input_tokens"] += tokens_in
            u["output_tokens"] += tokens_out
            u["cost_usd"] += cost_usd(model, tokens_in, tokens_out)

            output: PlanOutput | None = out["parsed"]
            if output is None:
                problems = [f"output did not match the schema: {out['parsing_error']}"]
                new_steps, assumptions, new_drops = [], [], []
            else:
                plan, problems = decode_plan(output)
                new_steps, assumptions = plan.steps, plan.assumptions
                new_drops = _new_drops(plan, dropped_before)
                check = validate_plan([*frozen, *new_steps], tool_schemas, limits.max_steps, frozen=frozen,
                                      has_dropped=bool(new_drops))
                problems += check.problems
                if new_steps and not new_drops:  # the model says it left nothing out: check that
                    problems += (request_count_problems(state["request"], new_steps) if start is None
                                 else silent_drop_problems(old_tail, new_steps))
                u["hallucinated_tools"] += len(check.hallucinated_tools)

            if not problems:
                break
            # Reject and ask again with the problems listed (counts as a replan).
            if u["replans"] >= limits.max_replans:
                return u | {"outcome": "failed", "error": "no valid plan: " + "; ".join(problems)}
            u["replans"] += 1
            messages = [*messages, HumanMessage(
                "Your plan was rejected by validation. Problems:\n- " + "\n- ".join(problems)
                + "\nReturn a corrected plan (same rules, same starting index).")]

        if start is not None and _calls(new_steps) == _calls(old_tail):
            # Replans follow deterministic 422s: the same steps would fail the same way.
            return u | {"outcome": "failed", "error": "replan made no progress (same steps as before)"}

        dropped = [*dropped_before, *new_drops]
        if outcome := infeasible_outcome(state.get("approval_policy", "human"), new_drops, new_steps, frozen):
            not_run = old_tail if start is not None else [Step(**s.model_dump()) for s in new_steps]
            return u | {
                "plan": [*frozen, *(s.model_copy(update={"status": "skipped"}) if s.status == "pending" else s
                                    for s in not_run)],
                "assumptions": [*state.get("assumptions", []), *assumptions],
                "dropped_requirements": dropped,
                "approved": False,
                "outcome": outcome,
                "error": f"{len(new_drops)} requirement(s) can't be done as asked",
            }

        return u | {
            "dropped_requirements": dropped,
            "plan": [*frozen, *[Step(**s.model_dump()) for s in new_steps]],
            "assumptions": [*state.get("assumptions", []), *assumptions],
            "current_step": start or 0,
            "created_ids": state.get("created_ids", {}),
            "approved": False,  # a new plan always needs its own approval
            "replan_from": None,
            "failure": None,
        }

    return planner


def _new_drops(plan: Plan, before: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """This plan's dropped requirements, without repeats of ones already recorded."""
    seen = {d["requirement"].strip().casefold() for d in before}
    new = []
    for d in plan.dropped_requirements:
        if (key := d.requirement.strip().casefold()) not in seen:
            seen.add(key)
            new.append(d.model_dump())
    return new


def _calls(steps: list) -> list[tuple[str, str]]:
    return [(s.tool, json.dumps(s.args, sort_keys=True)) for s in steps]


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
    return Plan(assumptions=output.assumptions, dropped_requirements=output.dropped_requirements,
                steps=steps), problems
