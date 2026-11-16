# Milestone 4a — Approval, Validation, Recovery

Milestone 4 is split into two parts. **4a** (this) covers approval, the validator, recovery and the guardrails. **4b** covers the Postgres checkpointer, crash safety and rollback.

## What was built

- **Graph:** `planner → approval → executor → validator → (recovery → executor | planner | summarizer) → summarizer`.
- **`approval`** pauses with `interrupt()` and is resumed with `Command(resume={"action": "approve" | "reject"})`. A first plan is shown in full; a replan is shown as a **diff** against the steps last approved. The policy is `human` by default; `auto` exists only for the eval runner and is recorded in `agent_runs.approval_policy` (migration 0003).
- **`validator`** checks each call's result: success, an `id` for creates, and returned fields matching what was sent (name, title, room, tier, booth number, dates). Failures are sorted into `transient` / `rule` / `invalid` / `mismatch`, based on the API's status and error code, never on its text.
- **`recovery`:**
  - **retry** for temporary errors: at most 2 retries per step, same arguments, no planner call and no new approval;
  - **replan** for rule or invalid-call errors: at most 2 per run;
  - **give up** when limits are reached, or on a result mismatch, since the write already happened and another write won't fix it.
- **`planner`** in replan mode keeps completed steps frozen and only writes the steps from the failed index on. If a plan fails validation, the planner gets the problems back as feedback and tries again; each attempt counts as a replan, as the spec says. A replan identical to the previous steps counts as **failed** ("no progress").
- **`summarizer`** is deterministic code, not an LLM call.
- **Guardrails** (`agent/guardrails.py`):
  - `jsonschema` checks argument types, enums and required fields against each tool's `inputSchema`;
  - completed steps are frozen, and a completed create can't be repeated;
  - LLM-call and **cost** budgets (`agent/pricing.py`) are checked before every LLM call;
  - `require_approval` makes the executor refuse to write without approval, even if the routing has a bug.
- **CLI:** there's no `--yes` any more. If input ends (EOF) at an approval prompt, the plan counts as rejected.
- **Checkpoint serializer (`agent/checkpoint.py`)** registers our state types, which resume will depend on in 4b.

## Key design decisions

1. **Approval belongs to a plan, not to a run.** A replan was written after the model saw tool output, so it gets its own approval, shown as a diff. An unchanged replan isn't a retry: 422s fail the same way every time.
2. **Recovery branches on error codes, not text.** The API's status and `error` code decide retry, replan or give up. The LLM only rewrites the plan; it never chooses the recovery path.
3. **Retry never goes through the planner,** so it costs no tokens, needs no new approval, and gives injected text no new way in.
4. **The replanner gets as little as possible:** typed facts (room, times, booth number), the error code, and the **field names** (not values) of completed results. The API's free-text `detail` goes inside a `<data>` block. A test checks that database text appears only inside that block, and a mutation check confirms the test catches a leak.
5. **The summarizer is a template,** because it runs after untrusted output. That also makes it free and testable.
6. **The cost budget fails closed.** `cost_usd` raises for a model with no price, because an unknown price would quietly switch the budget off.

## Spec deviations

- **Approval edits** ("approve with edits to the plan") aren't supported yet: you can only approve or reject. Editing fits better in the Milestone 5 UI.
- **"Max 2 attempts per step" is read as at most 2 retries** (3 calls in total).
- **No `retrieve` node yet** (Milestone 5).

## Verification

- **94 tests pass.** The 18 graph tests use a scripted fake LLM covering: auto and human approval, rejection, the executor refusing without approval, retry, retries used up, replan to another room (checking the diff), the replan prompt's data fence, unchanged replan, repeated create, the replan limit, a made-up tool name leading to a replan, a bad enum caught before the first write, result mismatch, the LLM-call budget, the cost budget, the audit log plus run metrics, and checkpoint serialization.
- **Mutation checks:** I broke each key behaviour on purpose: skip approval, never retry, allow an unchanged replan, allow a repeated create, skip the budget check, leak `detail` outside the data block, and drop the serializer registration. **Each one failed at least one test.**
- **Live run with `claude-sonnet-5-5` (done criterion).** Setup: an existing event with a hand-added 10:00 Room A "Keynote". Request: add a 10:00 Room A panel plus a booth. Result:
  - plan approved, then **422 `session_overlap`**;
  - replan approved from the diff `~ [0] add_session: room: "Room A" -> "Room B"`;
  - both steps completed, 1 replan, 2 LLM calls, **$0.0235**;
  - the audit log has seq 1 (Room A, error), 2 (Room B, ok) and 3 (booth, ok).

## Trade-offs and known risks

- **Untrusted text can still reach the approver.** In the live run, the replanner copied "booked by 'Keynote'" from the data block into an *assumption*, which is shown to the person approving. It can't trigger a tool call, but a malicious title could try to persuade the approver. Possible fixes: show assumptions separately from the diff and mark them "model-written", or strip quoted database text from assumptions.
- **Retrying creates isn't safe yet.** `api_unreachable` covers both "connection refused" (nothing was written) and "timed out" (the write may have happened). Retrying a timed-out create can make a duplicate. 4b's write-ahead `pending` rows plus reconciliation fix this.
- **Replan cost grows with the plan,** because each replan resends the system prompt plus the plan. Budgets cap it.
- **The validator only compares fields the API echoes back.** Datetimes are skipped because the API returns them converted to UTC.

## What could break

- **Adding a Pydantic model to state without adding it to `STATE_TYPES`** breaks resume in a future LangGraph. A test guards this.
- **Switching `LLM_MODEL` to a model missing from `agent/pricing.py`** makes the planner raise on its first call (fail closed).
- **`max_replans` also covers plans that fail validation,** so a model that keeps writing invalid plans uses up the replans meant for real conflicts.
