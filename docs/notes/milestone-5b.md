# Milestone 5b — Streaming

## What was built

- **Agent service** (`agent/runner.py`; run it with `uv run uvicorn agent.runner:app --port 8100`):
  - `POST /agent/runs` → `{thread_id, run_id}` (202). The run starts in the background.
  - `WS /agent/runs/{thread_id}/stream`: events, with the full history replayed on connect, so a late or reconnecting client misses nothing.
  - `GET /agent/runs/{thread_id}`: the status, read from the checkpoint: `starting`, `running`, `awaiting_approval`, `interrupted`, or the outcome.
  - `POST …/approve`, `POST …/reject {"reason"}`, `POST …/resume` (for a run that stopped mid-way).
  - `GET /` serves the page.
- **Events** (`agent/events.py`) are built from LangGraph's `tasks`, `updates` and `custom` stream modes: `node_started`, `retrieved`, `plan_ready`, `awaiting_approval`, `tool_called`, `step_result`, `retrying`, `replanning`, `completed`, `failed`, plus `snapshot`. The executor sends `tool_called` with `get_stream_writer()`, through a helper that does nothing outside a graph run.
- **`static/index.html`:** plain HTML and JavaScript, no external libraries. It has the request box, the plan (or the replan **diff**) with assumptions, Approve / Reject with a reason, a live event log, the summary, and a Resume button. It reconnects automatically, skips replayed events by `seq`, and accepts `?thread=<id>` to reopen a run.
- **Audit writes are off the event loop:** the executor's and retrieve node's `RunLogger` calls now use `asyncio.to_thread`, which matters now that the agent runs inside a server.

## Key design decisions

1. **A separate agent service.** The Event API stays a plain data service. The agent, which holds the LLM key and the checkpoints, runs in its own process and reaches data only through MCP.
2. **One graph per service, shared by all runs.** A compiled graph keeps no per-run state; that lives in the checkpointer, keyed by `thread_id`. One MCP session, one Postgres checkpointer and one LLM client avoid starting an MCP subprocess for every request or status check.
3. **Each run segment is a background task** that streams until `interrupt()` or the end. While a run waits for approval it exists only in Postgres, so it **survives a restart of the service**. A reconnecting client gets a `snapshot` built from the checkpoint.
4. **Terminal events are published last.** `awaiting_approval`, `completed` and `failed` are held back and published as the very last statement of the task, so anyone reacting to them finds a settled run. That's how both race conditions found live were fixed (see Verification).
5. **The page never parses server text as HTML.** Event data contains database text, document text and model output. Everything goes in with `textContent`; a test fails if `.innerHTML`, `.outerHTML`, `.insertAdjacentHTML` or `document.write` appear, and a mutation check confirms it.
6. **The page says assumptions are model-written.** The approval panel notes that assumptions and plan text come from the model and the documents. That's a first step on the 4a risk of untrusted text reaching the approver.

## Spec deviations

- **Extra events:** `retrieved` (shows RAG at work) and `snapshot` (status after a reconnect or restart).
- **Extra endpoints:** `GET /agent/runs/{thread_id}` and `POST …/resume`.
- **Separate service and port (8100),** rather than adding agent routes to the Event API.

## Verification

- **144 tests pass.** The 9 runner tests cover:
  - the full flow start → stream → approve → complete, checking event order, `seq` and resolved ids;
  - reject without writes;
  - retry and replan events, including the replan diff;
  - 404 / 409 / 422 errors and WebSocket close code 4404;
  - history replay for a late subscriber;
  - **a service restart while a run waits for approval;**
  - the page's ban on HTML-parsing calls;
  - the event mapping;
  - **an approval sent the instant `awaiting_approval` arrives.**
- **Mutation checks:** switching the page to `.innerHTML`, and publishing terminal events in the middle of the stream, each fail a test.
- **Live,** against this branch's Event API on port 8001 (confirmed through `/openapi.json`) and the agent service on 8101, with Sonnet and real embeddings. A WebSocket client stood in for the page:
  - **Streaming:** events arrived as they happened: retrieval at 2.2 s (8 chunks), the plan at 10.3 s (6 steps, $0.023), then `awaiting_approval`.
  - **Race 1, found live:** approving the instant `awaiting_approval` arrived got **409**. The event was published while the task was still finishing. A test reproduced it deterministically (a graph that keeps working 0.3 s after its last chunk), and it was fixed.
  - **Restart survival:** the agent service was restarted while that run waited for approval. The new process returned `awaiting_approval` from `GET`; the WebSocket opened with a `snapshot` of the 6 waiting steps; an immediate approval got 202; all 6 steps streamed and the run completed. `agent_runs` shows `completed`, with latency from the original start (114.7 s, including the restart).
  - **Race 2, found live:** `GET` straight after `completed` said `running`. Same root cause. Replacing the first fix with "publish terminal events last" fixed both.
  - **Final check:** a fresh run approved instantly completed 3 of 3 steps, and `GET` straight after `completed` returned `completed` ($0.017).

## Trade-offs and known gaps

- **Event history is in memory.** After a restart, a reconnecting client gets a `snapshot`, not the full old event log (the audit log in the database still has every call).
- **The shared MCP session is a single point of failure.** If the MCP subprocess dies, every run fails until the service restarts. A health check plus automatic restart would fix that.
- **No authentication on approve, reject or resume** (auth is a non-goal in the spec): anyone who can reach the port can approve a plan. Bind it to localhost, or put it behind auth, before exposing it.
- **No backpressure:** each subscriber's queue is unbounded. Fine for a few viewers.
- **`interrupted` runs need a click on "Resume".** Nothing resumes them automatically at startup.

## What could break

- **Two segments of one run in parallel:** guarded by a per-thread lock plus a `busy` check (409 `run_busy`). Bypassing `RunManager` would break this.
- **A different Event API on `EVENT_API_URL`** is the same risk as in 4b. The rollback preflight in the backlog would catch missing operations.
- **Proxies and WebSocket timeouts:** there are no ping frames from the server yet, so a proxy with an idle timeout could drop a socket while a run waits for approval. The page reconnects, and history replay plus `seq` filtering prevents duplicates.
