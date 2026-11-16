# Milestone 4b — Checkpointing, Crash Safety, Rollback

## What was built

- **Postgres checkpointer** (`agent/checkpoint.py`): `AsyncPostgresSaver` with our registered `SERDE`, keyed by `thread_id`. Its `checkpoint_*` tables are ignored by Alembic (`include_object` in `alembic/env.py`).
- **Write-ahead audit log** (`observability/run_logger.py`): `begin_action` commits a `pending` row **before** each tool call; `complete_action` records the outcome; `last_action` lets resume find a call that was in flight.
- **Reconciliation** (`agent/reconcile.py`): on resume, a `pending` row means "the call may have happened". The executor looks the object up by its natural key before calling again:
  - booth: booth number (exact, since it's unique per event);
  - session: room + start time (the overlap rule allows only one);
  - speaker: name;
  - event: name + dates, and only events created **after** the pending row.
  - If a read fails during this check, the step reports a temporary error, so recovery retries the *check*, never the create.
- **API (migration 0004):**
  - children of an event, and `sessions.speaker_id`, are now **`ON DELETE RESTRICT`**;
  - `DELETE /events/{id}` returns **409 `event_has_children`** while the event has children; deleting a speaker still assigned to a session returns **409 `speaker_in_use`**;
  - `action_status` gains `pending`;
  - the migration is hand-written: autogenerate left the new constraints unnamed and can't see enum changes, and Postgres can't drop an enum value, so the downgrade rebuilds the type.
- **MCP:** `delete_speaker` and `delete_event` (rollback mode only), and **`list_events`** (read), which reconciliation needs for events.
- **Rollback** (`agent/rollback.py`):
  - `rollback_targets` is the agreed query;
  - `logged()` writes each delete to `agent_actions` with `step_index = -1`;
  - `rollback()` is **[YOU WRITE]**.
  - It runs through a separate MCP process in `rollback` mode, after approval.
- **CLI:**
  - prints the `thread_id`;
  - `--resume <thread_id>` continues an interrupted run (back at the approval prompt, or from the last checkpoint);
  - `--rollback <run_id>` deletes what a run created, after asking;
  - a run that stops early (`failed`, `rejected` or `aborted`) after creating objects is **offered** a rollback.

## Key design decisions

1. **The checkpointer isn't enough on its own.** LangGraph saves state *after* each node, so a node interrupted by a crash runs again from the start. For a create, that means a duplicate, or for booths a 422 that hides a successful write. Write-ahead rows turn "run it again" into "check, then act".
2. **The `since` filter for events.** There's no unique key for events, so a same-name event from last year would otherwise look like ours, and later steps would attach sessions to the **wrong event**. Only events created after the pending row count. A mutation check confirms the test catches this.
3. **Fail closed when reconciliation can't decide.** "I couldn't check" is treated as temporary and retried, never as "it doesn't exist".
4. **`RESTRICT`, not `CASCADE`.** Rollback deletes newest first, so it never relies on cascades. RESTRICT makes the database refuse to delete anything something else still depends on, such as a session a person added by hand.
5. **Rollback is code, run by a separate process.** No LLM is involved, the agent process never has delete tools, and every delete is approved and logged.

## Spec deviations

- **`list_events` is a new read tool.** Without it, a crash during `create_event` can't be reconciled.
- **The spec's "delete tools only during rollback" is enforced by process mode,** as agreed in Milestone 2.

## Verification

- **Tests: 111 pass.** That includes 10 rollback tests: newest-first order and tool choice, 404, 409 with its reason, other errors, an exception that doesn't stop the rest, an unknown target type, the agreed target query, a full rollback through the real MCP server, and a hand-added session that keeps the event.
- **Crash tests** (`tests/test_crash_resume.py`) use the **real Postgres checkpointer** and a new graph and connection for each resume:
  - crash after a write: reconciled, no second call, no duplicate;
  - crash before a write: called again, and the abandoned row is marked `error`;
  - crash during `create_event` with an older same-name event: our event is found, and the booth goes on *our* event;
  - process dies at the approval prompt: the same plan resumes, and nothing ran before approval.
- **Mutation checks:** switching off reconciliation, dropping the `since` filter, and logging *after* the call instead of before each fail the crash tests.
- **Live kill-and-resume (done criterion):**
  - a run for "ResumeDemo" (event, 2 sessions, booth) was `SIGKILL`ed (exit 137) while waiting for approval;
  - before resuming, 0 ResumeDemo events existed;
  - `--resume <thread_id>` in a new process came back to the **same plan** with no new LLM call, I approved, and all 4 steps completed;
  - `agent_runs`: `completed`, latency measured from the original start (13.2 s);
  - `agent_actions`: seq 1–4, all `ok`, each with a target.
- **Live rollback (done criterion):** `--rollback <run_id>` on the ResumeDemo run listed 4 targets newest first (booth, session, session, event) and asked before deleting.
  - **First attempt:** 3 deleted, but the event delete got **405**. A uvicorn the user had started earlier from the main checkout (`main` code, which has no `DELETE /events`) was holding port 8000, and this branch's server had failed to bind. `rollback()` did what it should: it recorded the failure, carried on with the others, and reported "objects left behind" instead of success.
  - **Rerun against this branch's API (port 8001):** 3 `already_gone` (404), the event deleted, "Rollback complete", and `GET` on the event returns 404.
  - `agent_actions` keeps both attempts (seq 5–12, `step_index = -1`), including the failed one.
- **Correction about the earlier live runs:** the Milestone 3 end-to-end, 4a conflict and 4b kill-and-resume runs all ran against that same `main`-branch server on port 8000. The endpoints they used (create/list/get) are the same on `main` and these branches, and the database is shared, so those results stand. Only rollback needed new code.

`rollback()` was written by Claude at the user's request; the [YOU WRITE] exercise was skipped.

## Trade-offs and known gaps

- **Reconciliation keys are heuristics, apart from booths.** Two speakers with the same name in one event would look identical. An idempotency key on the API (a client-generated key stored with each create) would make this exact.
- **Reconciliation reads aren't written to the audit log.** They're reads, but a strict audit would want them too.
- **Checkpoint tables grow forever.** Nothing prunes old threads yet.
- **A mid-write kill was tested in pytest, not live.** Hitting a ~100 ms window from the shell isn't reliable; the live check kills at the approval boundary.

## What could break

- **Another server on `EVENT_API_URL`.** If a different API (an old branch, another service) answers on that port, the agent talks to it without noticing; that's exactly what happened in the first live rollback. Possible fix: have `/health` report a version, and have the agent check it at startup.
- **Adding a create tool without updating `CREATES` (run_logger), `DELETE_TOOLS` (rollback) and `find_existing` (reconcile)** leaves its objects without a rollback target, or makes them impossible to reconcile.
- **Schema change in `checkpoint_*`** when `langgraph-checkpoint-postgres` is upgraded: `setup()` migrates its own tables, but check the release notes before upgrading.
