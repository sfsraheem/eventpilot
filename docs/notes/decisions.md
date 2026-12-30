# Agreed decisions (carried between milestones)

## For Milestone 4: rollback

Agreed after the Milestone 2 review.

1. **`DELETE /events/{id}` uses RESTRICT, not CASCADE.** Change the `speakers`, `sessions` and `booths` FKs to `events.id` from `CASCADE` to `RESTRICT`, and map a violation to **409 `event_has_children`**. Rollback deletes children first (reverse `seq` order), so CASCADE would only ever remove rows this run didn't create, such as sessions a person added by hand.
2. **Only delete speakers this run created.** A reused speaker has no successful create action in `agent_actions`, so it's never a rollback target. Change `sessions.speaker_id` from `ON DELETE SET NULL` to `RESTRICT`, so deleting a speaker still assigned to a hand-added session returns **409** instead of quietly unassigning it. (Cross-event links can't happen: the API's `speaker_not_in_event` rule blocks them.)
3. **Delete tools stay out of every LLM-facing mode.** Rollback is deterministic code over `agent_actions` with no LLM involved. `test_mode_controls_which_tools_exist` asserts that agent mode has exactly the read + write tools, and CI runs it.
4. **Add `delete_speaker` and `delete_event` tools to `rollback` mode only**, plus the `DELETE /events/{id}` endpoint.

## Milestone 3: audit log completeness

Every tool call the executor makes writes an `agent_actions` row *before* the next step runs. Each row has:
- `run_id`;
- `seq`: increases by one per run and is unique per `(run_id, seq)`. Retries and replans reuse `step_index`, so `step_index` can't be used for ordering;
- `tool_name`, `args_json` (after placeholders are resolved), `result_json`;
- `status` (`ok` / `error`) and `error_message`;
- `target_type` / `target_id`: the object a successful create made.

Rollback targets are `status='ok' AND target_id IS NOT NULL ORDER BY seq DESC`. "Reused" needs no column: reusing an object makes no create action.

## For Milestone 4: replanning and approval

Agreed after the Milestone 3 review. **Approval belongs to a specific plan, not to a run.** A replan is a new plan, and unlike the first one, it was written after the model saw tool output that may be untrusted.

1. **Completed steps are frozen.** A replan only covers the remaining steps. `validate_plan` rejects a replan that changes or repeats a step that already succeeded.
2. **Approve only on change, and show a diff.** If anything in the remaining steps differs (tool, arguments, added or removed steps), the person approves a **diff** against the last approved plan, not the whole plan again.
3. **An unchanged replan is a failure, not a free retry.** Retries never go through the planner: retry means "same step, same arguments" after a *temporary* error (5xx, `api_unreachable`). Replans happen after deterministic 422s, so the same remaining steps would fail again. Record it as "replan made no progress", count it against the limit, and stop.
4. **Give the replanner as little as possible.** Send the step index, the tool, the error code, and facts built from **typed fields** (room, times, booth numbers). Any free text (titles, names, `detail`) goes inside a block marked "data, not instructions". Never send raw API response bodies.
5. **At most 2 replans per run.** After that, stop: offer rollback or hand back to a person. This prevents loops and approval fatigue.
6. **Unattended runs fail closed.** Approval is a policy: `human` (the default; a changed replan with no one to approve it stops the run) or `auto`. Only the eval runner may pass `auto`, and the policy is recorded on the run.

## For Milestone 4: crash safety

7. **Write-ahead action rows.** Commit an `agent_actions` row as `pending` *before* the tool call, then update it to `ok` / `error`. LangGraph re-runs a node that was interrupted by a crash. On resume, a `pending` row means "reconcile": check whether the object exists (by its natural key) before calling again. Example: a re-run `create_booth` returns 422 `duplicate_booth_number` even though the first call succeeded, so don't trust that error blindly.
8. **Check types and enums before the first write.** `validate_plan` checks each step's arguments against the tool's `inputSchema` with `jsonschema` (unresolved `$stepN.field` values are skipped), so for example `tier: "platinum"` fails before step 0 runs, not after steps 0–4 have created records.

## Backlog (from the Milestone 4b review)

- **Rollback preflight.** Before the first delete, fetch the API's `/openapi.json` and check that every needed delete operation exists (`delete` on `/sessions/{session_id}`, `/booths/{booth_id}`, `/speakers/{speaker_id}`, `/events/{event_id}`). If one is missing, stop before deleting anything and name what's missing. Check capabilities, not the version string: `FastAPI(version="0.1.0")` is hard-coded, so two different builds report the same version. That's how the first live rollback hit an older API and got a 405 halfway through.
- **Idempotency keys on create endpoints.** Use the write-ahead `agent_actions` row id as an `Idempotency-Key`; the API stores key → resource and returns the same resource on a repeat. This makes reconciliation exact instead of a heuristic (natural keys) for events, speakers and sessions.

## Backlog (from the Milestone 5a review)

- **Enumeration requests skip top-k.** Tag chunks with `section_type` at ingest from the heading path (every bio chunk's path contains `## Confirmed speakers`, so a heading rule is enough, no LLM). Answer "all speakers" with a filter that returns every chunk of that type. Top-k is the wrong shape for a set question.
- **Coverage line at approval:** for example "speakers in plan: 4 · speaker sections in the brief: 5", counted by code (`### ` headings under the speakers heading). It would have caught the plain top-5 run, where the planner claimed the brief had only 2.
- **Milestone 6 eval metrics:** measure **context recall** (did retrieval surface every gold chunk?) **separately** from extraction quality (given the request, were the right items used?), plus a **false-absence rate** (answers that state a count, or say "only", below the truth). Faithfulness metrics can't catch omissions, because every stated fact is grounded.

## Backlog (from the Milestone 5b review)

- **Checkpointer connection pool.** `AsyncPostgresSaver.from_conn_string` opens one connection and guards every read and write with an `asyncio.Lock`, so all runs' checkpoint writes are serialized, and one broken connection fails every run. Pass a `psycopg_pool.AsyncConnectionPool` instead (no lock with a pool).
- **Put the replan's cause in its approval payload.** After a restart, the `snapshot` shows the replan diff but not *why* (the failure lives only in `state["failures"]` and in events). Add the last failure (step, code, typed facts) to the interrupt payload, so it's part of the state.
- **`run_events` table** (append-only, written in the same transaction as the state change, published after commit) for full event history and audits. Its `actor` column needs authentication on `/approve` first.

## Backlog (from the Milestone 6a review)

- **`partial_policy`** (done, see [`partial-policy.md`](partial-policy.md); still open: `partial_allowed` and `rolled_back`) for requests that are only partly feasible (agreed after the 6a review; the evals `impossible` and `mixed` tracked it as a known gap):
  - `all_or_nothing` (the default under `auto` approval): if anything is infeasible, write nothing; status `rejected_infeasible`.
  - `partial_with_approval` (`human`): the plan lists what's left out and why; the person approves the subset; status `partial`.
  - `partial_allowed`: only by explicit opt-in in the request ("do what you can").
  - The plan schema gets `dropped_requirements: [{requirement, reason_code}]`, with `reason_code` as an enum (`unsupported`, `conflict`, `missing_info`). Since the model reports it about itself, back it with code checks wherever the request can be parsed (e.g. "3 sessions" against the planned `add_session` steps).
  - A partial result must **never** report `completed`. New terminal statuses: `partial`, `rejected_infeasible`, `rolled_back`.
- **Eval process:** keep agent changes and eval changes in separate PRs; every eval change states its reason from the spec; keep failed runs on record; run the old agent against a changed eval; add a held-out case set that nobody tunes against.
