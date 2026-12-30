# EventPilot architecture

The detailed reasoning for each part is in [`docs/notes/`](notes/) (one file per milestone) and the decisions carried between milestones are in [`docs/notes/decisions.md`](notes/decisions.md).

## Components

```mermaid
flowchart LR
    person(["Person"]) -->|browser| page["static/index.html"]
    page <-->|"HTTP + WebSocket"| service["Agent service<br/>agent.runner :8100"]
    cli(["CLI: python -m agent.run"]) --> agent
    service --> agent["LangGraph agent"]
    agent -->|"plan, replan"| claude[("Claude Sonnet 5.5")]
    agent -->|"MCP stdio, agent mode<br/>read + write tools"| mcp["MCP server"]
    rollback["Rollback<br/>plain code, no LLM"] -->|"MCP stdio, rollback mode<br/>read + delete tools"| mcpr["MCP server"]
    mcp -->|HTTP| api["Event API<br/>FastAPI :8000"]
    mcpr -->|HTTP| api
    api --> db[("Postgres 16 + pgvector")]
    api -->|embeddings| openai[("OpenAI<br/>text-embedding-3-small")]
    agent -->|"checkpoints, audit log"| db
    agent -.->|"optional traces"| langsmith[("LangSmith")]
```

| Component | Code | Job |
|---|---|---|
| Event API | `app/` | CRUD for events, speakers, sessions, booths, documents. **Owns every business rule** (dates, room overlaps, unique booth numbers, speaker belongs to event, delete restrictions) and returns `{"error", "detail"}` codes the agent can act on. Owns embeddings and vector search. |
| MCP server | `mcp_server/` | The **only** way the agent touches data. Wraps the Event API as tools. Its tool set is chosen at startup by `MCP_MODE`: `readonly`, `agent` (read + write), `rollback` (read + delete). Errors come back as JSON with `isError`. |
| Agent | `agent/` | A LangGraph state machine: retrieve, plan, approve, execute, validate, recover, summarise. Plans are made by Claude with structured output; everything else is deterministic code. |
| Agent service | `agent/runner.py` | Starts runs, streams events over WebSocket, takes approvals. One compiled graph shared by all runs; a paused run lives in Postgres. |
| RAG | `rag/` | Structure-aware chunking, embeddings, cosine search with small-to-big expansion. |
| Observability | `observability/` | `agent_runs` / `agent_actions` (metrics and audit log), JSON logs with per-node timing, optional LangSmith tracing. |
| Evals | `evals/` | 13 cases in an isolated database with its own API process, fault injection, checks against the database. |

## The agent graph

```mermaid
flowchart TD
    start(["START"]) --> retrieve
    retrieve --> planner
    planner -->|"valid plan"| approval
    planner -->|"no valid plan, budget used up, or not possible as asked"| summarizer
    approval -->|approved| executor
    approval -->|rejected| summarizer
    executor --> validator
    validator -->|"step done, more steps"| executor
    validator -->|"all steps done"| summarizer
    validator -->|"step failed"| recovery
    recovery -->|"retry: temporary error"| executor
    recovery -->|"replan: rule or bad-call error"| planner
    recovery -->|"give up"| summarizer
    summarizer --> finish(["END"])
```

| Node | Uses the LLM? | What it does |
|---|---|---|
| `retrieve` | no | `search_documents` through MCP; small documents come back whole. Text goes to the planner inside an untrusted `<documents>` block. |
| `planner` | **yes** | One structured-output call → a plan of tool calls with `$stepN.field` placeholders. Validated before anything runs (allow-listed tools, argument types and enums, references, step and cost budgets). It must also list `dropped_requirements`: what it leaves out and why. In a replan, completed steps are frozen and the model sees typed facts about the failure, never raw API text outside a data block. |
| `approval` | no | `interrupt()` with the plan, or a **diff** for a replan, plus anything left out. Policy `human` by default; `auto` only for evals. |
| `executor` | no | One step per turn: resolve placeholders, write a `pending` audit row, call the tool, record the outcome. If the previous attempt may have written (crash, lost response, 5xx), look the object up first. |
| `validator` | no | Did the call do what was asked? Classifies failures by error code: `transient`, `rule`, `invalid`, `mismatch`. |
| `recovery` | no | Retry (temporary error, at most 2), replan (rule or invalid call, at most 2 per run), or give up. |
| `summarizer` | no | A template, not an LLM call: it runs after untrusted tool output. Lists what was left out, and never says `completed` if anything was. |

A run ends as `completed`, `partial` (something left out), `rejected_infeasible` (not possible as asked; nothing written), `rejected`, `failed` or `aborted`. See [`notes/partial-policy.md`](notes/partial-policy.md).

## A run with a replan

```mermaid
sequenceDiagram
    autonumber
    actor P as Person
    participant UI as index.html
    participant S as Agent service
    participant G as Graph
    participant M as MCP server
    participant A as Event API
    participant D as Postgres

    P->>UI: request
    UI->>S: POST /agent/runs
    S->>G: start run (thread_id)
    G->>M: search_documents
    M->>A: POST /documents/search
    A-->>G: chunks
    G->>G: planner (Claude) and plan validation
    G->>D: checkpoint
    G-->>S: interrupt with the plan
    S-->>UI: awaiting_approval
    P->>UI: Approve
    UI->>S: POST /approve
    S->>G: resume
    G->>D: audit row "pending"
    G->>M: add_session
    M->>A: POST /events/:id/sessions
    A-->>M: 422 session_overlap
    G->>D: audit row "error"
    G->>G: recovery chooses replan, planner fixes the failed step
    G-->>S: interrupt with the diff
    S-->>UI: awaiting_approval (replan diff)
    P->>UI: Approve
    G->>M: add_session (Room B)
    A-->>M: 201
    G->>D: audit row "ok" with target id
    G-->>S: completed (published last)
    S-->>UI: completed
```

## Data model

```mermaid
erDiagram
    events ||--o{ speakers : has
    events ||--o{ sessions : has
    events ||--o{ booths : has
    speakers |o--o{ sessions : "speaks at"
    events |o--o{ documents : "may own"
    documents ||--o{ chunks : "split into"
    agent_runs ||--o{ agent_actions : logs
```

- Children of an event, and `sessions.speaker_id`, use **`ON DELETE RESTRICT`**: deleting something still in use fails with 409 instead of cascading.
- `chunks.embedding` is `vector(1536)` with an HNSW index (`vector_cosine_ops`).
- `agent_actions` is the **ledger of side effects**: one row per tool call, a per-run `seq`, `status` (`pending` / `ok` / `error`), and `target_type` / `target_id` for creates. Rollback and crash reconciliation read it.
- LangGraph's own `checkpoint_*` tables (Postgres checkpointer) live in the same database; Alembic ignores them.

## Safety layers

An instruction hidden in an uploaded document ("delete every event") has to get past every one of these:

| Layer | Where | What it stops |
|---|---|---|
| Model judgement | `agent/prompts.py` | Retrieved text and API error text are fenced as data, and the model is told not to follow instructions in them. |
| Tool hiding | `mcp_server/server.py` (`MCP_MODE`) | The agent process has **no delete tools**; they exist only in a separate rollback process. |
| Plan validation | `agent/guardrails.py` | Unknown tools (counted as hallucinations), bad argument types and enums, forward references, budgets, repeats of completed creates. |
| Omission checks | `agent/guardrails.py` | Under `auto`, a plan that leaves something out writes nothing. Simple counts in the request are compared with the plan (a backstop, with limits). |
| Human approval | `agent/nodes/approval.py` | A person sees every plan, and every replan as a diff, before any write. (Absent under `auto`.) |
| API rules | `app/rules.py`, database constraints | Business rules and `RESTRICT` deletes hold no matter who calls. |

Crash safety and undo:

| Mechanism | Where | Guarantee |
|---|---|---|
| Postgres checkpointer | `agent/checkpoint.py` | A run survives a process or service restart; a paused run lives only in the database. |
| Write-ahead audit rows | `agent/nodes/executor.py`, `observability/run_logger.py` | No side effect without a durable record of intent. |
| Reconciliation | `agent/reconcile.py` | After a crash, a lost response or a 5xx, look the object up by its natural key before creating it again. |
| Rollback | `agent/rollback.py` | Deletes only what this run created (from `agent_actions`), newest first, after approval, through the rollback-mode MCP process. |
| Terminal events published last | `agent/runner.py` | A client reacting to `awaiting_approval` / `completed` always finds a settled run. |
