# Milestone 6b — Docs

## What was built

- **`README.md`**, covering what SPEC §16 asks for:
  - what EventPilot does, with a demo from a real streamed run and a replan diff;
  - a Mermaid architecture diagram;
  - how to run it in 3 commands;
  - eight key design decisions and the main trade-offs;
  - the latest eval results;
  - what I'd do next;
  - the project layout.
- **`docs/architecture.md`:**
  - a component diagram and a table of what each component owns;
  - the agent graph, with a table of which nodes use the LLM (only the planner);
  - a sequence diagram of a run with a replan;
  - the data model;
  - the **safety layers** (model judgement, tool hiding, plan validation, human approval, API rules) and the crash-safety mechanisms, each with where it's enforced.
- **Generated eval section:** `python -m evals.report --update-readme` replaces the README's section between `<!-- eval-results:start -->` and `<!-- eval-results:end -->` with the latest report, so the published numbers always come from a real run. Tested.

## Decisions

- **The README states the known gaps next to the score.** 10/12, with the two failures explained, is more credible than a green table, and it matches the eval process agreed in 6a.
- **The demo is a real event stream** (from the 5b live run), not an invented transcript.
- **Every claim was checked against a run.** For example: "plain top-5 missed 3 of 5 speakers" (5a), $0.26 per full eval (6a), "a paused run survives a restart" (4b/5b).

## Verification

- **The quickstart from a fresh clone of `main`** (in the scratchpad): `cp .env.example .env`, keys set, `uv sync`, `alembic upgrade head`, the Event API and agent service started (on spare ports, since 8000 was taken), `/health` OK on both, the page served, and a real run that reached `awaiting_approval` and was rejected (2 planned steps, nothing written). The clone, including its copy of the keys, was deleted afterwards.
  - **Not checked:** `docker compose up -d` from a clone. Compose names its project after the folder, so a clone would start a *second* Postgres on 5433 next to the running one.
- **Tests:** 171 pass (including the README updater).
- **Mermaid diagrams** use quoted labels and no braces in messages, but weren't rendered locally (the Mermaid CLI needs `npx`, which this environment blocks). Check them in the PR's rendered view.

## Gaps

- **Screenshot (added after the UI redesign, PR #10):** `docs/images/ui.png` comes from a **real** run of the spec's request, paused for approval and captured with headless Chrome. The run was then rejected; its audit log shows only the retrieval read, so nothing was written. Capturing it also exposed three page issues, fixed in the same PR: the Approve button sat below the fold when there were many assumptions, a reopened run didn't show its request, and the lamps in the key pulsed.
- **The "3 commands" assume Docker and uv are installed,** and that ports 5433, 8000 and 8100 are free.
