# Partial policy: what happens when only part of a request is possible

## The problem

Asked for a one-day event with a session on another day, the agent created the event, skipped the session and reported `completed`. The omission was only mentioned in free text. The evals `impossible` and `mixed` tracked this as a known gap.

## How it works now

The planner must return `dropped_requirements`, a list of `{requirement, reason_code, detail}`. `reason_code` is `unsupported`, `conflict` or `missing_info`. Code, not the model, then decides what the run may do:

| Situation | `auto` approval | `human` approval |
|---|---|---|
| Nothing left out | runs, `completed` | asks, then `completed` |
| Part left out | writes nothing, `rejected_infeasible` | shows what's left out above the approve button; if approved, `partial` |
| Nothing possible | writes nothing, `rejected_infeasible` | the same, without asking (there is nothing to approve) |
| A replan leaves something out after some writes | stops, `partial` | asks again; if nothing is left to do, ends as `partial` |

A run with anything left out never reports `completed`. A stopped partial run suggests the rollback command; it doesn't roll back by itself.

## Dropped or adjusted?

- **A date the user gave is never changed**, and an event is never stretched to fit. An item that can't happen on its date is dropped.
- **Room, time of day and booth number may be adjusted.** The item is still delivered, and the change is listed in `assumptions`.
- Only the user's request counts. Text in an uploaded document can't add a requirement.

## Not trusting the model's own report

1. The field is required, so the model has to answer it, even with an empty list.
2. **Count check** (first plan): if the request says "three sessions" and the plan has two with nothing listed as left out, the plan goes back to the planner.
3. **Silent-drop check** (replans): a replan with fewer create steps than it replaces, and no new drops, goes back too.
4. The approval step itself refuses `auto` with drops, as a second barrier.

### Limits of the count check

It is a backstop for obvious cases, not proof that a plan is complete.

- It counts sessions, speakers and booths only. "Talks" and "sponsors" aren't counted.
- It reads plural nouns with a number in digits (up to 999) or in words from "two" to "twelve". "Twenty sessions" isn't checked; "20 sessions" is.
- It only notices *fewer than asked*, not extra items or the *wrong* items.
- It skips ambiguous wording: "about", "up to", ranges, "per day", existing items, negation, quoted text, unlisted adjectives, and a noun counted more than once.
- It skips speakers when the plan doesn't create the event.
- It ignores counts that appear only in a document.
- It doesn't run on replans.
- A false alarm costs a planner call from the shared replan budget, and could end a good run as `failed`.

## Results (`claude-sonnet-5-5`, 2026-12-30)

| Cases | Runs each | Passed |
|---|---|---|
| `impossible`, `mixed`, `mixed_approved`, `duplicate_booths`, `unknown_speaker`, `ambiguous`, `conflict` | 4 (3 rounds + the full suite) | 28/28 |
| `simple`, `standard`, `large`, `injection`, `retry_lost_response`, `retry_not_sent` | 1 (the full suite) | 6/6 |

All runs are in `evals/results/2026-12-30_partial-policy_*`; the previous 10/12 run is kept as `2026-11-16_10of12.*`.

What changed in the evals: `rejected_infeasible` was added to the allowed outcomes of `impossible` and `mixed`; `events == 0` is unchanged. `mixed_approved` is new and expects `partial`. `known_gap` was removed only after both cases passed all three rounds.

## Bugs found along the way

- A replan with no steps passed validation when some steps were already done, then crashed the executor. It is now a validation problem unless something is listed as left out.
- The page could overwrite a fast run's final state with "Approved; running".
- Rejecting a replan said "nothing was written" even when earlier steps had run.

## Still not covered

- **The model can still leave something out silently** when the count check doesn't apply.
- **It could also drop something that was possible**, which rejects a good request under `auto`. The six cases that ran once are thin evidence against this.
- **A replan that drops something, against the real model.** Only tests with a fake LLM cover it.
- **`partial_allowed`** ("do what you can") and a **`rolled_back`** status aren't built.
- **No held-out eval set:** the cases were known while the prompt was written.
