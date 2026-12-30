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


class DroppedRequirement(BaseModel):
    """Something the user explicitly asked for that the plan leaves out."""

    requirement: str = Field(description="What the user asked for, in a few words")
    reason_code: Literal["unsupported", "conflict", "missing_info"] = Field(
        description="unsupported: no tool can do it. conflict: it breaks a rule or another part of the "
        "request. missing_info: it needs information you can't sensibly assume."
    )
    detail: str = Field(description="One sentence: why it can't be done as asked")


class PlanOutput(BaseModel):
    """What the planner LLM returns. `dropped_requirements` has no default, so the model
    always has to answer the question, even if the answer is an empty list."""

    assumptions: list[str] = Field(
        default_factory=list,
        description="Anything you had to assume because the request didn't say (dates, rooms, times...)",
    )
    dropped_requirements: list[DroppedRequirement] = Field(
        description="Everything the user explicitly asked for that is NOT in the plan. "
        "Empty list if the plan covers the whole request"
    )
    steps: list[PlanStepOutput]


class Plan(BaseModel):
    """A parsed plan (args decoded)."""

    assumptions: list[str] = Field(
        default_factory=list,
        description="Anything you had to assume because the request didn't say (dates, rooms, times...)",
    )
    dropped_requirements: list[DroppedRequirement] = Field(default_factory=list)
    steps: list[PlannedStep]


class Step(PlannedStep):
    status: Literal["pending", "done", "failed", "skipped"] = "pending"
    attempts: int = 0
    result: dict | None = None
    error: str | None = None


FailureKind = Literal["transient", "rule", "invalid", "mismatch"]


class Failure(BaseModel):
    """What went wrong with one step, in a form recovery can branch on.

    `facts` are built from typed request fields (room, times, booth number...).
    `detail` is free text from the API and may contain database content an attacker
    wrote (titles, names), so it is only ever shown to the LLM inside a data block.
    """

    step_index: int
    tool: str
    kind: FailureKind
    code: str
    status: int
    detail: str = ""
    facts: dict[str, Any] = Field(default_factory=dict)


# completed            every planned step finished and nothing the user asked for was left out
# partial              the run created objects, but part of the request was left out
# rejected_infeasible  part (or all) of the request can't be done, so nothing was written
# rejected             a person said no to a plan or a replan
# failed / aborted     a step couldn't be completed / a budget ran out
Outcome = Literal["completed", "partial", "rejected_infeasible", "rejected", "failed", "aborted"]


class AgentState(TypedDict, total=False):
    request: str
    run_id: str                 # agent_runs.id for this run (audit log)
    context: list[str]          # retrieved chunks, as "[file #i] text" (untrusted content)
    retrieval_error: str | None  # why retrieval returned nothing, if it failed
    plan: list[Step]
    assumptions: list[str]
    dropped_requirements: list[dict]  # DroppedRequirement dumps, kept across replans
    current_step: int
    created_ids: dict[str, str]  # readable index, e.g. {"event_id": ..., "speaker:Ali Khan": ...}

    # approval
    approval_policy: Literal["human", "auto"]
    approved: bool
    approved_tail: list[dict]   # the remaining steps as last approved (for replan diffs)

    # execution / recovery
    last_call: dict | None      # {"step_index", "tool", "args", "ok", "data", "error"} from the executor
    failure: Failure | None
    failures: list[dict]        # every failure this run, for the summary
    decision: Literal["retry", "replan", "give_up"] | None  # recovery's last choice
    replan_from: int | None     # index where a replan's new steps start
    replans: int
    retries: int

    # guardrails / metrics
    hallucinated_tools: int
    llm_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float

    messages: list
    outcome: Outcome | None
    error: str | None           # why the run stopped, if it didn't complete
    summary: str | None
