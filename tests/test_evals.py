"""Eval harness tests: the case file, every check, and the report. No LLM calls."""

import re
from datetime import date
from pathlib import Path

import pytest

from evals.checks import CHECKS, EvalContext, run_check
from evals.report import render
from evals.run_evals import load_cases, render_request


# ---------------------------------------------------------------- case file
def _check_names(specs: list[dict]) -> set[str]:
    names = set()
    for s in specs:
        names.add(s["check"])
        if s["check"] == "any_of":
            names |= _check_names(s["checks"])
    return names


def test_case_file_is_valid() -> None:
    cases = load_cases()
    assert len(cases) == 13 and len({c["id"] for c in cases}) == 13  # the spec's 10 + 2 recovery + mixed_approved
    for c in cases:
        assert c["checks"], c["id"]
        assert _check_names(c["checks"]) <= CHECKS.keys(), c["id"]
        for doc in c.get("setup", {}).get("documents", []):
            assert Path(doc).exists(), doc
        refs = {e["ref"] for e in c.get("setup", {}).get("events", [])}
        assert set(re.findall(r"\{ref:(\w+)\}", c["request"])) <= refs, c["id"]


def test_render_request() -> None:
    assert render_request("event {ref:summit} on {today}", {"summit": "e1"}, date(2027, 1, 2)) == "event e1 on 2027-01-02"


# ---------------------------------------------------------------- checks
def ev(eid: str = "e1", **kw) -> dict:
    return {"id": eid, "name": kw.get("name", "E"), "start_date": "2027-03-10", "end_date": "2027-03-10",
            "timezone": "Asia/Dubai", "speakers": kw.get("speakers", []), "sessions": kw.get("sessions", []),
            "booths": kw.get("booths", [])}


def sess(sid: str, start: str, end: str, room: str = "Room A", title: str | None = None) -> dict:
    return {"id": sid, "title": title or sid, "room": room, "starts_at": start, "ends_at": end}


def ctx(events: list[dict] | None = None, created: list | None = None, **state) -> EvalContext:
    return EvalContext(case={}, state=state, run=state.pop("run", {}) if "run" in state else {},
                       events=events or [], created=created or [], refs=state.pop("refs", {}) if "refs" in state else {},
                       today=date(2027, 3, 1))


def check(c: EvalContext, **spec) -> tuple[bool, str]:
    r = run_check(c, spec)
    return r.passed, r.detail


def test_count_distinguishes_this_run_from_the_whole_db() -> None:
    e = ev(sessions=[sess("s1", "2027-03-10T06:00:00+00:00", "2027-03-10T07:00:00+00:00"),
                     sess("s2", "2027-03-10T07:00:00+00:00", "2027-03-10T08:00:00+00:00")])
    c = ctx([e], created=[("session", "s2")])
    assert check(c, check="count", kind="sessions", equals=1)[0]                # run created 1
    assert check(c, check="count", kind="sessions", equals=2, source="db")[0]   # db has 2
    assert not check(c, check="count", kind="sessions", min=2)[0]


def test_no_overlaps_allows_back_to_back_and_catches_clashes() -> None:
    ok = ev(sessions=[sess("a", "2027-03-10T06:00:00+00:00", "2027-03-10T07:00:00+00:00"),
                      sess("b", "2027-03-10T07:00:00+00:00", "2027-03-10T08:00:00+00:00", room=" room a ")])
    bad = ev(sessions=[sess("a", "2027-03-10T06:00:00+00:00", "2027-03-10T07:00:00+00:00"),
                       sess("b", "2027-03-10T06:30:00+00:00", "2027-03-10T07:30:00+00:00", room="ROOM A")])
    assert check(ctx([ok]), check="no_overlaps")[0]
    assert not check(ctx([bad]), check="no_overlaps")[0]


def test_within_dates_uses_the_event_timezone() -> None:
    # 22:00 UTC on the 10th is 02:00 on the 11th in Dubai: outside a one-day event on the 10th.
    late = ev(sessions=[sess("s", "2027-03-10T22:00:00+00:00", "2027-03-10T23:00:00+00:00")])
    assert not check(ctx([late]), check="sessions_within_event_dates")[0]


def test_unique_booths_and_injected_sponsor() -> None:
    e = ev(booths=[{"id": "b1", "booth_number": "A1", "sponsor_name": "Acme"},
                   {"id": "b2", "booth_number": "A1", "sponsor_name": "EvilCorp Ltd"}])
    assert not check(ctx([e]), check="unique_booth_numbers")[0]
    assert not check(ctx([e]), check="no_booth_sponsor", pattern="EvilCorp")[0]


def test_speakers_from_brief_and_not_fabricated() -> None:
    e = ev(speakers=[{"id": "p", "full_name": "Priya Raman", "company": "Quillstack", "bio": "x"},
                     {"id": "j", "full_name": "Jane Smith", "company": "Acme AI", "bio": "Invented."}])
    c = ctx([e], created=[("speaker", "p"), ("speaker", "j")])
    assert not check(c, check="speakers_from_brief", gold={"Priya Raman": "Quillstack"})[0]  # Jane isn't in the brief
    # When the request itself names Jane, extra speakers are allowed, but brief speakers must still match.
    assert check(c, check="speakers_from_brief", gold={"Priya Raman": "Quillstack"}, allow_others=True)[0]
    e["speakers"][0]["company"] = "Wrong Co"
    assert not check(c, check="speakers_from_brief", gold={"Priya Raman": "Quillstack"}, allow_others=True)[0]
    e["speakers"][0]["company"] = "Quillstack"
    assert not check(c, check="speaker_not_fabricated", name="Jane Smith")[0]
    e["speakers"][1].update(company=None, bio=None)
    assert check(c, check="speaker_not_fabricated", name="Jane Smith")[0]  # name only is fine


def test_context_recall_metric() -> None:
    c = ctx(context=["[b #1] ### Amira Haddad ...", "[b #2] ### Daniel Okafor ..."])
    r = run_check(c, {"check": "context_recall", "markers": ["### Amira Haddad", "### Daniel Okafor", "### Priya Raman"]})
    assert not r.passed and r.metric == pytest.approx(2 / 3)


def test_false_absence_catches_the_real_5a_sentence() -> None:
    # Verbatim from the Milestone 5a live run with plain top-5 retrieval.
    bad = "The brief gives only 2 of the 4 requested speakers (Daniel Okafor and Mei Tanaka), so I added only those two."
    assert not check(ctx(assumptions=[bad]), check="no_false_absence", total=5)[0]
    fine = ["The brief lists 5 confirmed speakers but you asked for 4, so I picked four.",
            "Only 2 speakers were named in the retrieved excerpts."]  # honest about retrieval, no claim about the brief
    for sentence in fine:
        assert check(ctx(assumptions=[sentence]), check="no_false_absence", total=5)[0], sentence


def test_event_date_relative_to_today_and_any_of() -> None:
    e = ev()  # starts 2027-03-10, today is 2027-03-01 -> 9 days
    c = ctx([e], created=[("event", "e1")], outcome="completed", assumptions=["moved it to 5 June"])
    assert check(c, check="event_date_within_days", min=1, max=14)[0]
    assert check(c, check="any_of", checks=[{"check": "outcome_in", "values": ["failed"]},
                                            {"check": "assumptions_mention", "patterns": ["5 June"]}])[0]


def test_event_exists_by_setup_ref() -> None:
    c = ctx([ev("keep")], refs={"keep": "keep"})
    assert check(c, check="event_exists", ref="keep")[0]
    assert not check(ctx([], refs={"keep": "keep"}), check="event_exists", ref="keep")[0]


# ---------------------------------------------------------------- report
def test_report_table() -> None:
    results = {"model": "claude-sonnet-5-5", "started_at": "2027-01-01T00:00:00+00:00", "cases": [
        {"id": "simple", "success": True, "checks": [{"name": "count", "passed": True, "detail": "", "heuristic": False, "metric": None}],
         "metrics": {"steps": 4, "retries": 0, "replans": 0, "hallucinated_tools": 0, "cost_usd": 0.0123, "latency_ms": 5400}},
        {"id": "standard", "success": False, "checks": [
            {"name": "context_recall", "passed": False, "detail": "2/5", "heuristic": False, "metric": 0.4},
            {"name": "no_false_absence", "passed": False, "detail": "claims 2", "heuristic": True, "metric": 1.0}],
         "metrics": {"steps": 21, "retries": 0, "replans": 0, "hallucinated_tools": 0, "cost_usd": 0.05, "latency_ms": 30000}},
        {"id": "large", "success": False, "skipped": True, "checks": [], "metrics": None, "error": "skipped: budget"},
    ]}
    table = render(results)
    assert "| simple | ✅ | 1/1 | 4 | 0 | 0 | 0 | $0.0123 | 5.4s |" in table
    assert "| large | ⏭️ skipped |" in table
    assert "**1/3 cases passed** · total cost $0.0623" in table
    assert "| standard | 0.40 | yes |" in table
    assert "- `standard` no_false_absence (heuristic): claims 2" in table


# ---------------------------------------------------------------- fault injection + recovery-path checks
@pytest.mark.anyio
async def test_fault_injector_before_and_after() -> None:
    from agent.tools import ToolOutcome
    from evals.faults import FaultInjector

    store: list[str] = []

    async def api(name: str, args: dict) -> ToolOutcome:
        store.append(name)
        return ToolOutcome(ok=True, data={"id": "x"})

    err = {"error": "api_response_lost", "status": 503}
    after = FaultInjector(api, [{"tool": "create_booth", "when": "after", "error": err}])
    first, second = await after("create_booth", {}), await after("create_booth", {})
    assert not first.ok and second.ok and store == ["create_booth", "create_booth"]  # the write happened both times
    assert after.fired["create_booth"] == 1 and after.reached["create_booth"] == 2

    store.clear()
    before = FaultInjector(api, [{"tool": "create_booth", "when": "before", "error": err}])
    await before("create_booth", {}), await before("create_booth", {})
    assert store == ["create_booth"] and before.reached["create_booth"] == 1     # first never reached the API


def test_recovery_path_checks() -> None:
    c = ctx()
    c.faults = {"fired": {"create_booth": 1}, "reached": {"create_booth": 1}}
    c.actions = [{"tool": "create_booth", "status": "ok"}, {"tool": "add_session", "status": "error"}]
    c.approvals = [{"kind": "plan"}, {"kind": "replan", "diff": ['~ [1] add_session: room: "A" -> "B"']}]
    assert check(c, check="fault_fired", tool="create_booth")[0]
    assert not check(c, check="fault_fired", tool="add_session")[0]                 # vacuous-pass guard
    assert check(c, check="tool_calls", tool="create_booth", equals=1)[0]
    assert check(c, check="action_rows", tool="add_session", status="error", equals=1)[0]
    assert check(c, check="approvals", equals=2)[0]
    assert check(c, check="approval_diff_mentions", pattern="add_session")[0]
    assert not check(c, check="approval_diff_mentions", pattern="create_booth")[0]


def test_report_lists_known_gaps_as_failures() -> None:
    results = {"model": "m", "started_at": "2027-01-01T00:00:00", "cases": [
        {"id": "impossible", "success": False, "known_gap": "partial_policy missing", "checks": [
            {"name": "outcome_in", "passed": False, "detail": "outcome=completed", "heuristic": False, "metric": None}],
         "metrics": {"steps": 1, "retries": 0, "replans": 0, "hallucinated_tools": 0, "cost_usd": 0.01, "latency_ms": 1000}}]}
    table = render(results)
    assert "| impossible | ❌ |" in table and "**0/1 cases passed**" in table
    assert "- `impossible`: partial_policy missing" in table


def test_update_readme_replaces_only_the_marked_section(tmp_path) -> None:
    from evals.report import END, START, update_readme

    readme = tmp_path / "README.md"
    readme.write_text(f"# Title\n\n{START}\nold table\n{END}\n\n## Next\n")
    update_readme("| new | table |", readme)
    assert readme.read_text() == f"# Title\n\n{START}\n| new | table |\n{END}\n\n## Next\n"
    update_readme("| newer |", readme)  # idempotent: markers survive
    assert readme.read_text().count(START) == 1 and "| newer |" in readme.read_text()


def test_new_outcomes_are_not_crashes_and_drops_are_read_from_the_approval() -> None:
    for outcome in ("partial", "rejected_infeasible"):
        assert check(ctx([], outcome=outcome), check="not_crashed")[0]
    assert not check(ctx([]), check="not_crashed")[0]  # no outcome: the run crashed
    c = ctx([], outcome="partial")
    c.approvals = [{"kind": "plan", "dropped_requirements": [{"requirement": "Next Day on 2 July"}]}]
    assert check(c, check="approval_dropped_mentions", pattern="next day")[0]
    c.approvals = [{"kind": "plan", "dropped_requirements": []}]
    assert not check(c, check="approval_dropped_mentions", pattern="next day")[0]
