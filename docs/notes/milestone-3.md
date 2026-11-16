# Milestone 3 — Planner + Executor

## What was built

- **`agent/state.py`:** `Step`, `PlannedStep`, `Plan`, and `AgentState` as in the spec. Also `PlanOutput` / `PlanStepOutput`: the shape the LLM actually returns (see decision 2).
- **`agent/nodes/planner.py`:** one Claude call with **native structured output** turns the request into a plan. `decode_plan` turns each step's `args_json` into a dict, and `validate_plan` checks the plan before anything runs.
- **`agent/nodes/executor.py`:** runs **one step per graph turn**. It fills in placeholders, calls the MCP tool, writes the audit row, and updates `plan` / `created_ids`. A failure skips the remaining steps; recovery comes in Milestone 4.
- **`agent/placeholders.py`:** `resolve_placeholders` **[YOU WRITE]** plus `find_references` (provided).
- **`agent/guardrails.py`:** checks plans for unknown (hallucinated) tools, missing or unknown arguments (from each tool's MCP `inputSchema`), references to steps that don't run earlier, index order, and the `MAX_STEPS` budget.
- **`agent/tools.py`:** the MCP bridge. It starts the server over stdio in `agent` mode and loads the tool specs and `event://schema`. Results are parsed into `ToolOutcome(ok, data, error)`.
- **`agent/graph.py`:** `START → planner → gate → executor ⟲ → END`. `gate` is where Milestone 4's `interrupt()` approval goes; for now it calls an optional `confirm` callback.
- **`agent/run.py`:** the command-line runner, `uv run python -m agent.run "<request>"`. It asks y/N before running the plan; `--yes` skips the prompt.
- **`observability/run_logger.py`:** writes `agent_runs` and `agent_actions`.
- **Migration 0002:** adds `agent_actions.seq` (unique per run), `target_type` and `target_id`. The HNSW index is now declared on the `Chunk` model, so autogenerate stops trying to drop it.
- **CI:** `.github/workflows/tests.yml` runs pytest against a Postgres + pgvector service.

## Key design decisions

1. **Planner/executor split.** The LLM is called once, to produce a plan we can inspect, validate and approve. Deterministic code runs that plan. Execution costs no tokens, can be tested with fakes, and has no LLM to inject into while it runs.
2. **Arguments arrive as a JSON *string* (`args_json`).** With native structured outputs, every object in the schema is closed (`additionalProperties: false`). On the first live run, `args: dict` came back as `{}` and the plan collapsed to one step. A string field works with every provider's schema mode; `decode_plan` parses it, and bad JSON becomes a plan problem.
3. **No temperature.** Claude Sonnet 5.5 and Haiku 5.5 return 400 on any non-default sampling parameter, and from API version `2026-10-21` every model does. So the spec's "temperature 0" isn't possible. Plan consistency comes from the schema, `validate_plan` and (Milestone 6) evals.
4. **`method="json_schema"`.** LangChain's default structured-output method forces a tool call, and forced `tool_choice` returns 400 on Sonnet 5.5.
5. **The executor calls MCP through a raw `ClientSession`**, not LangChain tool wrappers. Those wrappers turn errors into plain text, which would lose `isError` and the `{"error","detail","status"}` envelope that Milestone 4's recovery logic branches on. `langchain-mcp-adapters` still manages the stdio connection.
6. **Audit before advancing.** `log_action` commits before the executor returns, so a crash right after a successful write can't lose the record of it. `seq` is taken under a row lock on the run. Logged arguments are the **resolved** ones (real ids).
7. **Plans are never mutated.** The executor copies steps, and `resolve_placeholders` must not mutate `args`. The plan keeps `$step0.id` while the audit log holds the real id, which matters once Milestone 4 checkpoints state.
8. **`recursion_limit = MAX_STEPS + 10`.** LangGraph counts every node run against a default limit of 25. A 30-step plan would crash partway through without this; a test covers 60 steps.

## Spec deviations

- **Placeholders resolve from step results, not `created_ids`.** The spec's own example (`$step0.id`) points at step results. `created_ids` is a readable index for the summary.
- **No `temperature=0` on Claude** (decision 3).
- **Argument checking against tool schemas started here, not in Milestone 4**, because the first live run showed what happens without it.

## Trade-offs

- **`args_json` costs some escaping effort for the model, and loses schema enforcement on the arguments themselves.** `validate_plan` checks required and unknown argument names; types are still checked by the MCP server and the API.
- **The audit logger is synchronous SQLAlchemy inside async nodes,** so it briefly blocks the event loop. That's fine for one run at a time; use a thread or an async engine for concurrent runs (Milestone 5).
- **A plan can contradict its own assumptions.** In a live run, an assumption said "Sara speaks at the first session" while the plan assigned her to the second. Evals should check the plan, not the explanation.

## What could break

- **`MAX_STEPS` set above roughly 2,000** isn't a recursion problem, but a single plan that large will be slow and expensive. Milestone 4 adds cost budgets.
- **Structured-output support can change per model.** If you switch `LLM_MODEL`, run `agent.run` once without `--yes` and answer `n` at the prompt: you see the plan, and nothing is written.
- **The Event API must be running.** Otherwise every step fails with `api_unreachable`.
- **CI fails until `resolve_placeholders` is implemented.**

## Live verification (planner only, no writes)

Model `claude-sonnet-5-5`, 7.8 s, 3,521 tokens in / 1,107 out. The request: a 1-day meetup with 3 sessions, 1 speaker and 2 booths. It produced a valid 7-step plan with correct placeholders, back-to-back sessions and unique booth numbers.

## End-to-end run (done criterion)

`uv run python -m agent.run --yes "Set up a one-day meetup called PyDubai on 10 April 2027 in Dubai with 3 sessions, 1 speaker (Sara Ahmed, ML engineer at Careem) and 2 sponsor booths"`

- **All 7 steps `done`.** The API reports 1 speaker, 3 sessions and 2 booths. Sessions are at 10:00, 11:15 and 13:30 Dubai time (stored as 06:00 / 07:15 / 09:30 UTC), and Sara is assigned to the second one.
- **`agent_runs`:** `completed`, `success=true`, 7 steps, 0 failed, 3,521 / 1,044 tokens, 8.7 s end to end.
- **`agent_actions`:** `seq` 1–7 in order, all `ok`, each with `target_type` set (event, speaker, 3 × session, 2 × booth).
- **The assumption/plan mismatch happened again:** "Sara Ahmed is the speaker for the first session only", but the plan assigns her to session 2. That's two runs out of two, so it's a candidate eval case for Milestone 6.

`resolve_placeholders` was written by Claude at the user's request; the [YOU WRITE] exercise was skipped.
