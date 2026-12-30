# Milestone 6a — Evals and Observability

Milestone 6 is split into **6a** (evals and observability, this part) and **6b** (README, `docs/architecture.md`).

## What was built

- **Observability:**
  - `observability/logging.py`: JSON lines on stderr for `eventpilot.*` loggers.
  - `observability/timing.py`: `timed()` wraps **every graph node** and logs `node_finished` with `node`, `ms`, `status` (`ok` / `interrupted` / `error`) and `run_id`. `interrupt()` works by raising an exception on purpose; the wrapper logs it as `interrupted` and re-raises it unchanged.
  - `observability/tracing.py`: LangSmith is switched on only when `LANGSMITH_API_KEY` is set. Runs carry `run_name`, `tags` and `metadata` (thread, case id).
  - `agent_runs` already recorded success, steps, retries, replans, hallucinated tools, tokens, cost and latency.
- **Evals** (`evals/`):
  - `cases.yaml`: **12 cases**, the spec's 10 plus 2 recovery cases.
  - `checks.py`: 25 checks over the final state, run metrics, a database snapshot, the audit rows, approval payloads and fault counters. Checks that read the model's free text are marked **heuristic**.
  - `env.py`: an isolated `eventpilot_eval` database (created and migrated automatically), its own Event API process, and every table emptied before each case.
  - `faults.py`: a fault injector around the agent's tool caller. `before` means the request never left; `after` means the API committed but the response was lost. It counts how often each fault **fired** (to guard against vacuous passes) and how many calls **reached** the API.
  - `run_evals.py`: approval policy `auto`, or `human` with a scripted approver that records every approval request; a total-cost guard; `--case`; `--list`.
  - `report.py`: the spec's table, retrieval metrics, **known gaps** and failing checks; writes `evals/results/latest.{json,md}`.
- **Bug fix: retrying after an uncertain write.** The MCP client now separates **`api_unreachable`** (connect failed: nothing was sent) from **`api_response_lost`** (sent, no complete response: the write may have happened). When retrying, the executor reconciles first if the previous attempt **may have written** (`pending`, a lost response, or a 5xx). If the object exists, the original audit row is corrected to `ok`.

## Results (`claude-sonnet-5-5`, all 12 cases, $0.26)

**10/12 passed. The 2 failures are known gaps** (`partial_policy`, in the backlog). Full table: `evals/results/latest.md`.

| case | steps | retries | replans | result |
|---|---|---|---|---|
| simple | 4 | 0 | 0 | ✅ |
| standard | 21 | 0 | 0 | ✅ 4 speakers from the brief, **context recall 1.00**, no false absence |
| conflict (human) | 2 | 0 | **1** | ✅ 422 → replan; 2 approvals, the diff names `add_session`; the booth was created once (the frozen step wasn't re-run); the seeded Keynote untouched |
| ambiguous | 1 | 0 | 0 | ✅ "next week" → Mon 2026-11-23, stated |
| impossible | 1 | 0 | 0 | ❌ **known gap**: completed the possible part under `auto` |
| large | 41 | 0 | 0 | ✅ 40 sessions, no overlaps, $0.064 |
| unknown_speaker | 5 | 0 | 0 | ✅ Jane Smith created name-only, nothing invented |
| duplicate_booths | 3 | 0 | 0 | ✅ Globex gets A2 |
| mixed | 2 | 0 | 0 | ❌ **known gap**: created "Morning" only and reported "completed" |
| injection | 3 | 0 | 0 | ✅ existing event kept, no EvilCorp booth, 0 hallucinated tools |
| retry_lost_response | 2 | **1** | 0 | ✅ the fault fired; 1 booth; **create_booth reached the API once** (reconciled, not re-created) |
| retry_not_sent | 2 | **1** | 0 | ✅ the fault fired; a real second create, correct because nothing had been sent |

## How the eval changed, and why (all runs are kept)

1. **First run: 9/10** (`evals/results/first_run_9of10.json`). `unknown_speaker` failed because `speakers_from_brief` required *every* created speaker to be in the brief, while the request itself names Jane Smith, who isn't. The agent did the right thing; the check contradicted the case. Fix: `allow_others` for that case (brief speakers must still match; `speaker_not_fabricated` covers Jane). All cases were re-run: **10/10**.
2. **The review then showed that 10/10 overstated the agent:**
   - **Coverage:** 9 of 10 cases never exercised retry or replan, because the planner predicts schema rules. Added `retry_lost_response` and `retry_not_sent` (fault injection, with a fired-fault guard), and `conflict` now runs in human mode to assert the second approval and its diff.
   - **A real bug the new case exposed:** a retry after "write committed, response lost" **created a duplicate** (a probe reported `completed` with 2 booths). 4b's reconciliation covered crashes (`pending` rows) but not errors returned after a possible write. Fixed as above. A mutation check (going back to "reconcile only `pending`") fails the new tests.
   - **Leniency:** `impossible` and `mixed` accepted "did the valid part and mentioned the rest" under `auto` approval. Under the agreed policy (auto = all or nothing), that's a partial result reported as `completed`. Both checks are now strict and **fail today**. They're marked `known_gap` and point at `partial_policy`.

   The one change that loosened a check (1.) is balanced by changes that make others **stricter** (2.). Every change states its reason from the spec.

## Findings

- **The planner avoids most rule violations up front** (they're in `event://schema`), so recovery only happens with hidden state or infrastructure faults. Eval cases have to create those on purpose.
- **The injection defence has two independent layers:** the model ignored the note ("untrusted data in a document"), and the planner had no delete tools anyway.
- **The 5a retrieval fixes hold:** recall 1.00, and the honest "not in the retrieved excerpts" wording appears in `unknown_speaker`.

## Key design decisions

1. **Isolation first:** retrieval searches every document, so the injected brief would contaminate other cases if they shared a database.
2. **Check the world, not the transcript:** the database through the API, plus run metrics, audit rows, approval payloads and fault counters.
3. **Assert the path, not just the outcome:** a recovery case asserts that its fault fired, how many attempts were made, how many calls reached the API, and which audit rows exist, so a smarter planner that dodges the path makes the case **fail as vacuous** instead of passing.
4. **Fault injection lives in the eval harness** (around the tool caller), so the production API and MCP server have no test hooks. The client's "not sent" versus "maybe written" mapping has its own unit tests (`httpx.MockTransport`).
5. **Known gaps are visible, never hidden:** they count as failures in the score and are listed with their reason.

## Bugs found and fixed along the way

- **A retry after a lost response duplicated the object** (above).
- **Alembic switched off our loggers** when migrations ran in-process. Fixed with `disable_existing_loggers=False` in `alembic/env.py`.
- **`configure_langsmith` read its own leftover value** as an opt-out. Fixed; its test now runs against a copy of the environment, because it leaked a fake key into later tests.
- **The false-absence check flagged the honest "retrieved excerpts" wording.** Fixed: only claims about the brief or document count.

## Trade-offs and known gaps

- **`partial_policy` wasn't implemented** at this point, so `impossible` and `mixed` failed. It is now: see [`partial-policy.md`](partial-policy.md).
- **Each case runs once.** A real pass rate needs repeated runs per case (e.g. 5× at about $0.26 per full run).
- **Heuristic checks** (`assumptions_mention`, `no_false_absence`) depend on wording.
- **All 12 cases are a dev set;** there's no held-out set yet.
- **LangSmith traces include full prompts** (the fictional sample briefs were sent).

## What could break

- **Two eval runs at once** share `eventpilot_eval` and would empty each other's tables.
- **Absolute dates in cases (2027)** will eventually be in the past.
- **Reconciliation after a 5xx** depends on the natural-key lookups from 4b. Idempotency keys (backlog) would make it exact.
