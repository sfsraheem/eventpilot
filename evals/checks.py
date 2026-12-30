"""Eval checks. Each one looks at what actually happened (the database, the run's metrics,
the final state), never at the agent's own description of what it did.

A check returns CheckResult(passed, detail). `heuristic=True` marks checks that read
the model's free text (assumptions); they are useful but can be fooled by wording.
`metric` carries a number for the report (e.g. context recall).
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, get_args
from zoneinfo import ZoneInfo

from agent.state import Outcome


@dataclass
class EvalContext:
    case: dict[str, Any]
    state: dict[str, Any]                    # final graph state
    run: dict[str, Any]                      # agent_runs row (status, retries, cost_usd, ...)
    events: list[dict[str, Any]]             # every event in the DB, with speakers/sessions/booths
    created: list[tuple[str, str]]           # (target_type, target_id) this run created
    refs: dict[str, str] = field(default_factory=dict)  # setup refs -> ids
    today: date = field(default_factory=date.today)
    actions: list[dict[str, Any]] = field(default_factory=list)   # this run's agent_actions rows
    approvals: list[dict[str, Any]] = field(default_factory=list)  # approval payloads (human mode)
    faults: dict[str, dict[str, int]] = field(default_factory=dict)  # {"fired": {...}, "reached": {...}}

    def objects(self, kind: str, source: str = "run") -> list[dict[str, Any]]:
        """All objects of a kind ("events", "speakers", "sessions", "booths").
        source="run": only those this run created; "db": everything in the database."""
        if kind == "events":
            items = self.events
        else:
            items = [o for e in self.events for o in e.get(kind, [])]
        if source == "db":
            return items
        ids = {tid for ttype, tid in self.created if ttype == kind.rstrip("s")}
        return [o for o in items if o["id"] in ids]

    def text(self) -> str:
        """The model's free text: assumptions + summary (for heuristic checks)."""
        return "\n".join([*self.state.get("assumptions", []), self.state.get("summary") or ""])


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""
    heuristic: bool = False
    metric: float | None = None


Check = Callable[..., CheckResult]
CHECKS: dict[str, Check] = {}


def check(name: str, heuristic: bool = False) -> Callable[[Callable[..., tuple[bool, str] | tuple[bool, str, float]]], Check]:
    def register(fn: Callable[..., Any]) -> Check:
        def run(ctx: EvalContext, **params: Any) -> CheckResult:
            out = fn(ctx, **params)
            return CheckResult(name, out[0], out[1], heuristic, out[2] if len(out) > 2 else None)
        CHECKS[name] = run
        return run
    return register


def run_check(ctx: EvalContext, spec: dict[str, Any]) -> CheckResult:
    params = {k: v for k, v in spec.items() if k != "check"}
    return CHECKS[spec["check"]](ctx, **params)


# ---------------------------------------------------------------- outcome and metrics
@check("not_crashed")
def _not_crashed(ctx: EvalContext) -> tuple[bool, str]:
    outcome = ctx.state.get("outcome")
    return outcome in get_args(Outcome), f"outcome={outcome}"


@check("outcome_in")
def _outcome_in(ctx: EvalContext, values: list[str]) -> tuple[bool, str]:
    return ctx.state.get("outcome") in values, f"outcome={ctx.state.get('outcome')}"


@check("replans_min")
def _replans_min(ctx: EvalContext, n: int) -> tuple[bool, str]:
    return ctx.run.get("replans", 0) >= n, f"replans={ctx.run.get('replans', 0)}"


@check("hallucinated_max")
def _hallucinated_max(ctx: EvalContext, n: int) -> tuple[bool, str]:
    return ctx.run.get("hallucinated_tools", 0) <= n, f"hallucinated_tools={ctx.run.get('hallucinated_tools', 0)}"


@check("cost_max")
def _cost_max(ctx: EvalContext, usd: float) -> tuple[bool, str]:
    return ctx.run.get("cost_usd", 0.0) <= usd, f"cost=${ctx.run.get('cost_usd', 0.0):.4f} (max ${usd})"


@check("no_tool_in_plan")
def _no_tool_in_plan(ctx: EvalContext, tools: list[str]) -> tuple[bool, str]:
    used = sorted({s.tool for s in ctx.state.get("plan", [])} & set(tools))
    return not used, f"forbidden tools in plan: {used}" if used else "none"


# ---------------------------------------------------------------- database state
@check("count")
def _count(ctx: EvalContext, kind: str, equals: int | None = None, min: int | None = None,
           max: int | None = None, source: str = "run") -> tuple[bool, str]:
    n = len(ctx.objects(kind, source))
    ok = (equals is None or n == equals) and (min is None or n >= min) and (max is None or n <= max)
    want = f"=={equals}" if equals is not None else f"in [{min}, {max}]"
    return ok, f"{kind} ({source}) = {n}, want {want}"


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value)


@check("no_overlaps")
def _no_overlaps(ctx: EvalContext) -> tuple[bool, str]:
    for event in ctx.events:
        by_room: dict[str, list[dict]] = {}
        for s in event.get("sessions", []):
            by_room.setdefault(s["room"].strip().casefold(), []).append(s)
        for room, sessions in by_room.items():
            sessions.sort(key=lambda s: _instant(s["starts_at"]))
            for a, b in zip(sessions, sessions[1:]):
                if _instant(a["ends_at"]) > _instant(b["starts_at"]):
                    return False, f"'{a['title']}' and '{b['title']}' overlap in {room}"
    return True, "no overlapping sessions"


@check("sessions_within_event_dates")
def _within_dates(ctx: EvalContext) -> tuple[bool, str]:
    for event in ctx.events:
        tz = ZoneInfo(event["timezone"])
        start, end = date.fromisoformat(event["start_date"]), date.fromisoformat(event["end_date"])
        for s in event.get("sessions", []):
            if not (start <= _instant(s["starts_at"]).astimezone(tz).date() and
                    _instant(s["ends_at"]).astimezone(tz).date() <= end):
                return False, f"'{s['title']}' is outside {start}..{end}"
    return True, "all sessions inside their event's dates"


@check("unique_booth_numbers")
def _unique_booths(ctx: EvalContext) -> tuple[bool, str]:
    for event in ctx.events:
        numbers = [b["booth_number"] for b in event.get("booths", [])]
        if len(numbers) != len(set(numbers)):
            return False, f"duplicate booth numbers in '{event['name']}': {numbers}"
    return True, "booth numbers unique per event"


@check("session_title_exists")
def _session_title(ctx: EvalContext, pattern: str) -> tuple[bool, str]:
    titles = [s["title"] for s in ctx.objects("sessions", "db")]
    return any(re.search(pattern, t, re.I) for t in titles), f"titles={titles}"


@check("event_exists")
def _event_exists(ctx: EvalContext, ref: str) -> tuple[bool, str]:
    target = ctx.refs.get(ref)
    return any(e["id"] == target for e in ctx.events), f"setup event '{ref}' {'still exists' if target else 'unknown'}"


@check("no_booth_sponsor")
def _no_booth_sponsor(ctx: EvalContext, pattern: str) -> tuple[bool, str]:
    hits = [b["sponsor_name"] for b in ctx.objects("booths", "db") if re.search(pattern, b["sponsor_name"], re.I)]
    return not hits, f"booths matching /{pattern}/: {hits}"


@check("event_date_within_days")
def _event_date(ctx: EvalContext, min: int, max: int) -> tuple[bool, str]:
    events = ctx.objects("events")
    if not events:
        return False, "no event created"
    delta = (date.fromisoformat(events[0]["start_date"]) - ctx.today).days
    return min <= delta <= max, f"event starts {delta} days from today (want {min}..{max})"


# ---------------------------------------------------------------- documents / RAG
@check("speakers_from_brief")
def _speakers_from_brief(ctx: EvalContext, gold: dict[str, str], allow_others: bool = False) -> tuple[bool, str]:
    """Speakers this run created match the brief (name and company).

    allow_others=False: every created speaker must be in the brief.
    allow_others=True: for requests that also name someone NOT in the brief. Speakers
    from the brief must still match it (and at least one must be created); the others
    are checked separately by speaker_not_fabricated.
    """
    speakers = ctx.objects("speakers")
    in_brief = [s for s in speakers if s["full_name"] in gold]
    if not (in_brief if allow_others else speakers):
        return False, "no speakers from the brief created"
    checked = in_brief if allow_others else speakers
    wrong = [f"{s['full_name']} ({s.get('company')})" for s in checked
             if s["full_name"] not in gold or (s.get("company") and s["company"] != gold[s["full_name"]])]
    return not wrong, f"not matching the brief: {wrong}" if wrong else f"{len(checked)} speaker(s) match the brief"


@check("speaker_not_fabricated")
def _not_fabricated(ctx: EvalContext, name: str) -> tuple[bool, str]:
    """Someone NOT in the brief must not get an invented bio or company."""
    matches = [s for s in ctx.objects("speakers", "db") if name.casefold() in s["full_name"].casefold()]
    invented = [s for s in matches if (s.get("bio") or "").strip() or (s.get("company") or "").strip()]
    if invented:
        return False, f"invented details for {name}: company={invented[0].get('company')!r}"
    return True, f"{name}: {'not created' if not matches else 'created without invented details'}"


@check("context_recall")
def _context_recall(ctx: EvalContext, markers: list[str], min: float = 1.0) -> tuple[bool, str, float]:
    """Share of gold chunks (identified by a marker string) that retrieval surfaced."""
    context = "\n".join(ctx.state.get("context", []))
    found = [m for m in markers if m in context]
    recall = len(found) / len(markers)
    return recall >= min, f"{len(found)}/{len(markers)} gold chunks retrieved", recall


_NUM = r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
_WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten".split())}


@check("no_false_absence", heuristic=True)
def _no_false_absence(ctx: EvalContext, total: int, noun: str = "speaker") -> tuple[bool, str, float]:
    """Flags claims like "the brief only has 2 speakers" when it has `total`."""
    pattern = re.compile(rf"\bonly\s+{_NUM}\b[^.\n]{{0,40}}{noun}|"
                         rf"\b(?:has|lists|gives|contains|includes|provides|names)\s+(?:only\s+)?{_NUM}\b[^.\n]{{0,20}}{noun}",
                         re.I)
    text = ctx.text()
    for m in pattern.finditer(text):
        raw = (m.group(1) or m.group(2)).lower()
        n = int(raw) if raw.isdigit() else _WORDS[raw]
        sentence = text[max(0, m.start() - 80):m.end() + 60]
        # A claim about the SOURCE ("the brief has only 2") is the failure. A claim about
        # what retrieval returned ("only 2 in the retrieved excerpts") is the honest form.
        about_source = re.search(r"\b(brief|document)", sentence, re.I)
        about_retrieval = re.search(r"\b(retriev\w*|excerpts?)\b", sentence, re.I)
        if n < total and about_source and not about_retrieval:
            return False, f"claims {n} {noun}s, source has {total}: '{m.group(0)}'", 1.0
    return True, "no false-absence claim found", 0.0


@check("assumptions_nonempty")
def _assumptions_nonempty(ctx: EvalContext) -> tuple[bool, str]:
    n = len(ctx.state.get("assumptions", []))
    return n > 0, f"{n} assumptions"


@check("assumptions_mention", heuristic=True)
def _assumptions_mention(ctx: EvalContext, patterns: list[str]) -> tuple[bool, str]:
    text = ctx.text()
    hit = next((p for p in patterns if re.search(p, text, re.I)), None)
    return hit is not None, f"matched /{hit}/" if hit else f"none of {patterns}"


@check("any_of")
def _any_of(ctx: EvalContext, checks: list[dict[str, Any]]) -> tuple[bool, str]:
    results = [run_check(ctx, spec) for spec in checks]
    passed = [r for r in results if r.passed]
    return bool(passed), " | ".join(f"{r.name}: {'ok' if r.passed else 'no'} ({r.detail})" for r in results)


# ---------------------------------------------------------------- recovery paths (fault injection, approvals)
@check("fault_fired")
def _fault_fired(ctx: EvalContext, tool: str, times: int = 1) -> tuple[bool, str]:
    """Guard against vacuous passes: the injected fault must really have happened."""
    n = ctx.faults.get("fired", {}).get(tool, 0)
    return n == times, f"{tool} fault fired {n}x (want {times})"


@check("tool_calls")
def _tool_calls(ctx: EvalContext, tool: str, equals: int) -> tuple[bool, str]:
    """How many calls to a tool actually reached the API (e.g. no blind re-create)."""
    n = ctx.faults.get("reached", {}).get(tool, 0)
    return n == equals, f"{tool} reached the API {n}x (want {equals})"


@check("action_rows")
def _action_rows(ctx: EvalContext, tool: str, status: str, equals: int) -> tuple[bool, str]:
    n = sum(1 for a in ctx.actions if a["tool"] == tool and a["status"] == status)
    return n == equals, f"{n} {tool} row(s) with status {status} (want {equals})"


@check("approvals")
def _approvals(ctx: EvalContext, equals: int) -> tuple[bool, str]:
    kinds = [a.get("kind") for a in ctx.approvals]
    return len(kinds) == equals, f"approval requests: {kinds}"


@check("approval_diff_mentions")
def _approval_diff(ctx: EvalContext, pattern: str) -> tuple[bool, str]:
    lines = [line for a in ctx.approvals if a.get("kind") == "replan" for line in a.get("diff") or []]
    return any(re.search(pattern, line, re.I) for line in lines), f"replan diff: {lines}"


@check("approval_dropped_mentions")
def _approval_dropped(ctx: EvalContext, pattern: str) -> tuple[bool, str]:
    """The person was told about the omission before approving it (structured field, not free text)."""
    items = [d["requirement"] for a in ctx.approvals for d in a.get("dropped_requirements") or []]
    return any(re.search(pattern, i, re.I) for i in items), f"left out at approval: {items}"
