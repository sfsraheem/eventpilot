from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field


class PlannedStep(BaseModel):
    """What the LLM produces for one step. Runtime fields live on `Step`."""

    index: int = Field(description="0-based position of this step in the plan")
    tool: str = Field(description="Exact name of one of the available tools")
    args: dict[str, Any] = Field(
        description='Tool arguments. Use "$stepN.field" to reference an earlier step\'s '
        'result, e.g. {"event_id": "$step0.id"}'
    )
    depends_on: list[int] = Field(
        default_factory=list, description="Indexes of earlier steps this step needs"
    )


class PlanStepOutput(BaseModel):
    """One step as the LLM writes it. `args_json` is a JSON *string*: native structured
    outputs close every object (additionalProperties: false), so a free-form `args`
    object comes back empty. A string field survives every provider's schema mode."""

    index: int = Field(description="0-based position of this step in the plan")
    tool: str = Field(description="Exact name of one of the available tools")
    args_json: str = Field(
        description='Tool arguments encoded as a JSON object string, e.g. '
        '{"event_id": "$step0.id", "title": "Keynote"}'
    )
    depends_on: list[int] = Field(default_factory=list, description="Indexes of earlier steps this step needs")


class PlanOutput(BaseModel):
    """What the planner LLM returns."""

    assumptions: list[str] = Field(
        default_factory=list,
        description="Anything you had to assume because the request didn't say (dates, rooms, times...)",
    )
    steps: list[PlanStepOutput]


class Plan(BaseModel):
    """A parsed plan (args decoded)."""

    assumptions: list[str] = Field(
        default_factory=list,
        description="Anything you had to assume because the request didn't say (dates, rooms, times...)",
    )
    steps: list[PlannedStep]


class Step(PlannedStep):
    status: Literal["pending", "done", "failed", "skipped"] = "pending"
    attempts: int = 0
    result: dict | None = None
    error: str | None = None


class AgentState(TypedDict, total=False):
    request: str
    run_id: str                 # agent_runs.id for this run (audit log)
    context: list[str]          # retrieved chunks (Milestone 5)
    plan: list[Step]
    assumptions: list[str]
    approved: bool              # Milestone 4
    current_step: int
    created_ids: dict[str, str]  # readable index, e.g. {"event_id": ..., "speaker:Ali Khan": ...}
    replans: int
    hallucinated_tools: int
    input_tokens: int
    output_tokens: int
    messages: list
    error: str | None           # run-level failure (e.g. invalid plan)
    summary: str | None
