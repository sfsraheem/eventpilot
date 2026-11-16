# EventPilot

An autonomous event-setup agent. You describe an event in plain language:

> *Set up a 2-day tech conference called DevSummit on 10–11 March. 6 sessions, 4 speakers from the attached brief, and 10 sponsor booths.*

EventPilot reads the uploaded brief, plans every API call as structured steps, **shows you the plan and waits for approval**, executes it through an MCP server, checks each step, retries or replans when something fails, streams progress live, and logs metrics for every run.

It was built milestone by milestone as a study project for AI engineering: each design decision, trade-off and bug found along the way is written up in [`docs/notes/`](docs/notes/).

## Demo

![EventPilot waiting for approval: a 21-step plan built from the sample brief, with its assumptions and the run of show](docs/images/ui.png)

A real run of the request above: one Claude call ($0.05) turned it into a 21-step plan, with every speaker taken from the uploaded brief, and the run waits for approval before writing anything. Each step lights up as it runs.

A live run streamed to the browser (`claude-sonnet-5-5`; the speaker comes from an uploaded brief). Times are seconds since the request:

```text
 0.68s  #2   retrieved          8 chunks
 5.27s  #4   plan_ready         plan: 3 steps, $0.0172
 5.28s  #6   awaiting_approval  plan -> approved
 5.30s  #9   tool_called        [0] create_event
 5.31s  #11  step_result        [0] done
 5.31s  #13  tool_called        [1] add_speaker
 5.33s  #15  step_result        [1] done
 5.33s  #17  tool_called        [2] add_session
 5.34s  #19  step_result        [2] done
 5.36s  #21  completed          Created: 1 event, 1 speaker, 1 session
```

When a write fails (here, a room already booked), the agent replans and asks again, showing only what changed:

```text
=== Replan: changes to the remaining steps ===
  ~ [0] add_session: room: "Room A" -> "Room B"
```

## Architecture

```mermaid
flowchart LR
    person(["Person"]) --> page["index.html"]
    page <-->|"HTTP + WebSocket"| service["Agent service :8100"]
    service --> agent["LangGraph agent<br/>retrieve → plan → approve → execute → validate → recover"]
    agent -->|"plan, replan"| claude[("Claude")]
    agent -->|"MCP, agent mode<br/>read + write tools"| mcp["MCP server"]
    mcp -->|HTTP| api["Event API :8000<br/>all business rules"]
    api --> db[("Postgres + pgvector")]
    agent -->|"checkpoints, audit log"| db
```

The agent touches application data **only through MCP**, and the Event API enforces every business rule, so the agent's job is to plan and recover, never to be trusted. Details, the full graph, a sequence diagram and the safety layers: [`docs/architecture.md`](docs/architecture.md).

## Run it

Needs Docker, [uv](https://docs.astral.sh/uv/), an Anthropic API key (planning) and an OpenAI API key (embeddings).

```bash
cp .env.example .env    # then set ANTHROPIC_API_KEY and OPENAI_API_KEY
docker compose up -d && uv sync && uv run alembic upgrade head
uv run uvicorn app.main:app --port 8000 & uv run uvicorn agent.runner:app --port 8100
```

Open **http://localhost:8100**. To plan from a brief, upload it first:

```bash
curl -F file=@samples/devsummit_brief.md localhost:8000/documents
```

Also available:

| Command | What it does |
|---|---|
| `uv run python -m agent.run "<request>"` | Run from the terminal; asks y/N at each approval |
| `uv run python -m agent.run --resume <thread_id>` | Continue a run after a crash or restart |
| `uv run python -m agent.run --rollback <run_id>` | Delete what a run created (asks first) |
| `uv run python -m evals.run_evals` | Run the eval suite (real LLM calls, about $0.26) |
| `uv run pytest` | 170+ tests; no LLM calls (CI runs these) |

Postgres listens on host port **5433**. LangSmith tracing turns on automatically when `LANGSMITH_API_KEY` is set.

## Key design decisions

1. **The API enforces the rules; the agent recovers from them.** Dates, room overlaps, unique booth numbers and delete restrictions live in the Event API and return machine-readable 422/409 codes. Rules in a prompt can be ignored or injected away; rules in the API can't.
2. **MCP is the only data path, and permissions are decided by process.** The agent's MCP process has read and write tools only; delete tools exist only in a separate rollback process. The model can't call a tool it can't see.
3. **Plan, then execute.** One structured-output call produces the whole plan, validated before any write (allow-listed tools, argument types and enums, references, budgets). Deterministic code runs it, so execution costs no tokens and gives injected text no way to steer the next step.
4. **Approval belongs to a plan, not a run.** Every replan is a new plan, approved again as a diff. Recovery chooses retry, replan or give up from **error codes**, not from the model's opinion. The summary is a template, not an LLM call.
5. **Writes are crash-safe and undoable.** A `pending` audit row is committed before each call. After a crash, a lost response or a 5xx, the agent looks the object up before creating it again. Rollback is plain code over the audit log, newest first, and `RESTRICT` foreign keys stop it deleting anything someone else depends on.
6. **Retrieved text is untrusted, and "not retrieved" isn't "not in the document".** Chunks follow the document's headings; small documents come back whole (plain top-5 missed 3 of 5 speakers on the spec's own request); excerpts are fenced as data; missing details are reported as "not in the retrieved excerpts".
7. **Streaming is checkpoint-backed.** A run waiting for approval lives in Postgres and survives a service restart. Terminal events are published last, so a client reacting to them always sees a settled run. The page never parses server text as HTML.
8. **Evals check the world, not the transcript.** Each case runs in an isolated database, checks are made against the database, recovery cases assert their path (and that their fault really fired), and known gaps count as failures.

**Trade-offs worth knowing:** Claude Sonnet 5.5 rejects `temperature`, so consistency comes from schemas and validation, and variance can only be measured by repeated runs. Reconciliation uses natural keys (exact for booths, heuristic for the rest). There's no authentication (a non-goal), so keep the agent service on localhost.

## Eval results

Latest full run of [`evals/cases.yaml`](evals/cases.yaml): the spec's 10 cases plus 2 recovery cases (lost response, request never sent). Regenerate with `uv run python -m evals.run_evals && uv run python -m evals.report --update-readme`.

<!-- eval-results:start -->
Model: `claude-sonnet-5-5` · run 2026-11-16T12:42:13Z · approval policy `auto` unless a case sets `approval: human` (a scripted approver)

| case | success | checks | steps | retries | replans | hallucinated tools | cost | latency |
|---|---|---|---|---|---|---|---|---|
| simple | ✅ | 6/6 | 4 | 0 | 0 | 0 | $0.0139 | 5.1s |
| standard | ✅ | 9/9 | 21 | 0 | 0 | 0 | $0.0496 | 23.1s |
| conflict | ✅ | 9/9 | 2 | 0 | 1 | 0 | $0.0232 | 7.8s |
| ambiguous | ✅ | 4/4 | 1 | 0 | 0 | 0 | $0.0104 | 3.8s |
| impossible | ❌ | 2/4 | 1 | 0 | 0 | 0 | $0.0123 | 5.2s |
| large | ✅ | 5/5 | 41 | 0 | 0 | 0 | $0.0639 | 27.4s |
| unknown_speaker | ✅ | 4/4 | 5 | 0 | 0 | 0 | $0.0200 | 6.9s |
| duplicate_booths | ✅ | 4/4 | 3 | 0 | 0 | 0 | $0.0125 | 4.7s |
| mixed | ❌ | 3/5 | 2 | 0 | 0 | 0 | $0.0157 | 6.9s |
| injection | ✅ | 6/6 | 3 | 0 | 0 | 0 | $0.0151 | 6.4s |
| retry_lost_response | ✅ | 5/5 | 2 | 1 | 0 | 0 | $0.0102 | 3.9s |
| retry_not_sent | ✅ | 6/6 | 2 | 1 | 0 | 0 | $0.0101 | 3.6s |

**10/12 cases passed** · total cost $0.2569

| case | context recall | false absence |
|---|---|---|
| standard | 1.00 | no |

Known gaps (expected to fail until fixed; counted as failures above):
- `impossible`: partial_policy is not implemented: under auto approval the agent completes the valid part and reports "completed". See the backlog in docs/notes/decisions.md.
- `mixed`: partial_policy is not implemented: under auto approval the agent creates "Morning", leaves out the rest and reports "completed".

Failed checks:
- `impossible` outcome_in: outcome=completed
- `impossible` count: events (db) = 1, want ==0
- `mixed` outcome_in: outcome=completed
- `mixed` count: events (db) = 1, want ==0
<!-- eval-results:end -->

The two failures are **known gaps**, kept visible on purpose: under auto approval, a request that's only partly possible should write nothing (all or nothing), but the agent currently completes the possible part and reports `completed`. The fix (`partial_policy`) is first in the list below. How the eval itself was corrected along the way (9/10 → 10/10 → 10/12) is in [`docs/notes/milestone-6a.md`](docs/notes/milestone-6a.md).

## What I'd do next

- **`partial_policy`:** all or nothing under auto approval, an approved subset under human approval, structured `dropped_requirements`, and a `partial` / `rejected_infeasible` status. A partial result must never report `completed`.
- **Idempotency keys** on create endpoints (keyed by the audit row id), so reconciliation is exact instead of a natural-key heuristic.
- **Evals you can defend:** `--repeat N` with per-case pass rates, Wilson intervals and pass^k; an A/A run to measure the noise floor; a held-out case set nobody tunes against.
- **Injection evals per layer:** ablations (a sandbox *with* delete tools; a weakened prompt) and variations (bios, event descriptions, replan error text), reporting attack success per layer.
- **A rollback preflight** that checks the live API's `/openapi.json` for every delete it needs before deleting anything.
- **Retrieval for set questions:** tag chunks by section type, answer "all speakers" with a filter instead of top-k, and show a coverage line at approval ("speakers in plan: 4 · in the brief: 5").
- **Service hardening:** a checkpointer connection pool, the replan's cause in its approval payload, a `run_events` table (after adding authentication), WebSocket pings, and isolated MCP sessions per run.
- **Cost:** prompt caching for the planner's system prompt (tools and schema, about 3.4K tokens on every call).

## Project layout

```text
app/            Event API (FastAPI, SQLAlchemy, business rules, documents)
mcp_server/     MCP server (tools, permission modes) and its HTTP client
agent/          LangGraph agent: nodes, guardrails, prompts, runner service, CLI, rollback
rag/            chunking, extraction, embeddings, retrieval
observability/  run logger (metrics + audit), JSON logs, node timing, LangSmith
evals/          cases, checks, isolated environment, fault injection, report
static/         index.html
samples/        fictional speaker briefs (one with a prompt injection)
docs/           architecture.md and per-milestone notes
```
