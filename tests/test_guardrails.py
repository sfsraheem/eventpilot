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
    assert "'start_date' is a required property" in check.problems[0]


def test_wrong_type_is_caught() -> None:
    schema = {"create_booth": {"type": "object", "properties": {"booth_number": {"type": "string"}},
                               "required": ["booth_number"]}}
    check = validate_plan([step(0, "create_booth", booth_number=7)], schema, 10)
    assert "booth_number: 7 is not of type 'string'" in check.problems[0]


def test_placeholders_pass_uuid_fields() -> None:
    schema = {"add_session": {"type": "object", "properties": {"event_id": {"type": "string", "format": "uuid"}}}}
    plan = [step(0, "add_session"), step(1, "add_session", event_id="$step0.id")]
    assert validate_plan(plan, schema, 10).ok


def test_frozen_steps_cannot_change() -> None:
    frozen = [step(0, "create_event", name="X")]
    changed = [step(0, "create_event", name="Y"), step(1, "add_session")]
    assert "already succeeded and cannot be changed" in validate_plan(changed, TOOLS, 10, frozen=frozen).problems[0]


def test_plan_diff() -> None:
    from agent.guardrails import plan_diff

    old = [{"index": 2, "tool": "add_session", "args": {"room": "A", "title": "T"}},
           {"index": 3, "tool": "create_booth", "args": {"booth_number": "1"}}]
    new = [step(2, room="B", title="T"), step(3, "add_speaker", full_name="Z"), step(4, "create_booth", booth_number="2")]
    assert plan_diff(old, new) == [
        '~ [2] add_session: room: "A" -> "B"',
        '- [3] create_booth {"booth_number": "1"}',
        '+ [3] add_speaker {"full_name": "Z"}',
        '+ [4] create_booth {"booth_number": "2"}',
    ]


def test_unknown_args() -> None:
    check = validate_plan([step(0, "create_event", name="X", start_date="2027-01-01", venue="Hall")], STRICT, 10)
    assert "unknown args ['venue']" in check.problems[0]


def test_decode_plan_parses_args_json_and_reports_bad_json() -> None:
    out = PlanOutput(dropped_requirements=[], steps=[
        PlanStepOutput(index=0, tool="create_event", args_json='{"name": "X"}'),
        PlanStepOutput(index=1, tool="add_session", args_json="{not json"),
        PlanStepOutput(index=2, tool="add_session", args_json='["a list"]'),
    ])
    plan, problems = decode_plan(out)
    assert plan.steps[0].args == {"name": "X"}
    assert plan.steps[1].args == {} and plan.steps[2].args == {}
    assert len(problems) == 2 and "step 1" in problems[0] and "step 2" in problems[1]
