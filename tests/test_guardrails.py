from agent.guardrails import validate_plan
from agent.nodes.planner import decode_plan
from agent.state import PlannedStep, PlanOutput, PlanStepOutput

ANY = {"properties": {}, "required": []}  # schema that accepts any args
TOOLS = {"create_event": ANY, "add_session": ANY, "add_speaker": ANY}
STRICT = {"create_event": {"properties": {"name": {}, "start_date": {}, "timezone": {}},
                           "required": ["name", "start_date"]}}


def step(i: int, tool: str = "add_session", depends_on: list[int] | None = None, **args) -> PlannedStep:
    return PlannedStep(index=i, tool=tool, args=args, depends_on=depends_on or [])


def test_valid_plan() -> None:
    plan = [step(0, "create_event", name="X"), step(1, event_id="$step0.id", depends_on=[0])]
    assert validate_plan(plan, TOOLS, max_steps=10).ok


def test_hallucinated_tool_is_reported() -> None:
    check = validate_plan([step(0, "delete_all_events")], TOOLS, max_steps=10)
    assert not check.ok
    assert check.hallucinated_tools == ["delete_all_events"]


def test_reference_to_a_later_step_is_rejected() -> None:
    plan = [step(0, event_id="$step1.id"), step(1, "create_event")]
    assert "does not run before it" in validate_plan(plan, TOOLS, 10).problems[0]


def test_self_reference_is_rejected() -> None:
    assert not validate_plan([step(0, "create_event", x="$step0.id")], TOOLS, 10).ok


def test_bad_depends_on_is_rejected() -> None:
    assert not validate_plan([step(0, "create_event", depends_on=[3])], TOOLS, 10).ok


def test_indexes_must_be_sequential() -> None:
    plan = [step(0, "create_event"), step(2, "create_event")]
    assert "indexes must be" in validate_plan(plan, TOOLS, 10).problems[0]


def test_step_budget() -> None:
    plan = [step(i, "create_event") for i in range(5)]
    assert "limit is 3" in validate_plan(plan, TOOLS, max_steps=3).problems[0]


def test_empty_plan() -> None:
    assert not validate_plan([], TOOLS, 10).ok


def test_missing_required_args() -> None:
    check = validate_plan([step(0, "create_event", name="X")], STRICT, 10)
    assert "missing required args ['start_date']" in check.problems[0]


def test_unknown_args() -> None:
    check = validate_plan([step(0, "create_event", name="X", start_date="2027-01-01", venue="Hall")], STRICT, 10)
    assert "unknown args ['venue']" in check.problems[0]


def test_decode_plan_parses_args_json_and_reports_bad_json() -> None:
    out = PlanOutput(steps=[
        PlanStepOutput(index=0, tool="create_event", args_json='{"name": "X"}'),
        PlanStepOutput(index=1, tool="add_session", args_json="{not json"),
        PlanStepOutput(index=2, tool="add_session", args_json='["a list"]'),
    ])
    plan, problems = decode_plan(out)
    assert plan.steps[0].args == {"name": "X"}
    assert plan.steps[1].args == {} and plan.steps[2].args == {}
    assert len(problems) == 2 and "step 1" in problems[0] and "step 2" in problems[1]
