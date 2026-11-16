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
