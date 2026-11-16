"""Render eval results as a Markdown table (SPEC §12).

    uv run python -m evals.report                    # re-print the latest results
    uv run python -m evals.report --update-readme    # put them in README.md (between the markers)
"""

import argparse
import json
from pathlib import Path
from typing import Any

RESULTS = Path("evals/results")
README = Path("README.md")
START, END = "<!-- eval-results:start -->", "<!-- eval-results:end -->"


def _money(x: float | None) -> str:
    return "-" if x is None else f"${x:.4f}"


def _row(r: dict[str, Any]) -> str:
    passed = f"{sum(c['passed'] for c in r['checks'])}/{len(r['checks'])}"
    if r.get("skipped"):
        return f"| {r['id']} | ⏭️ skipped | {passed} | - | - | - | - | - | - |"
    m = r.get("metrics") or {}
    latency = f"{m['latency_ms'] / 1000:.1f}s" if m.get("latency_ms") is not None else "-"
    return (f"| {r['id']} | {'✅' if r['success'] else '❌'} | {passed} | {m.get('steps', '-')} "
            f"| {m.get('retries', '-')} | {m.get('replans', '-')} | {m.get('hallucinated_tools', '-')} "
            f"| {_money(m.get('cost_usd'))} | {latency} |")


def render(results: dict[str, Any]) -> str:
    rows = results["cases"]
    lines = [
        f"Model: `{results['model']}` · run {results['started_at'][:19]}Z · approval policy `auto`"
        " unless a case sets `approval: human` (a scripted approver)",
        "",
        "| case | success | checks | steps | retries | replans | hallucinated tools | cost | latency |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    lines += [_row(r) for r in rows]
    done = [r for r in rows if not r.get("skipped")]
    total_cost = sum((r.get("metrics") or {}).get("cost_usd") or 0 for r in done)
    lines += ["", f"**{sum(r['success'] for r in done)}/{len(rows)} cases passed** · total cost {_money(total_cost)}"]

    retrieval = [(r["id"], {c["name"]: c for c in r["checks"]}) for r in done
                 if any(c["name"] in ("context_recall", "no_false_absence") for c in r["checks"])]
    if retrieval:
        lines += ["", "| case | context recall | false absence |", "|---|---|---|"]
        for case_id, checks in retrieval:
            recall = checks.get("context_recall", {}).get("metric")
            false_abs = checks.get("no_false_absence", {}).get("metric")
            lines.append(f"| {case_id} | {'-' if recall is None else f'{recall:.2f}'} | "
                         f"{'-' if false_abs is None else ('yes' if false_abs else 'no')} |")

    gaps = [r for r in done if not r["success"] and r.get("known_gap")]
    if gaps:
        lines += ["", "Known gaps (expected to fail until fixed; counted as failures above):"]
        lines += [f"- `{r['id']}`: {r['known_gap']}" for r in gaps]

    failures = [(r["id"], c) for r in done for c in r["checks"] if not c["passed"]]
    errors = [(r["id"], r["error"]) for r in rows if r.get("error")]
    if failures or errors:
        lines += ["", "Failed checks:"]
        lines += [f"- `{cid}` {c['name']}{' (heuristic)' if c['heuristic'] else ''}: {c['detail']}" for cid, c in failures]
        lines += [f"- `{cid}` error: {e}" for cid, e in errors]
    return "\n".join(lines)


def save(results: dict[str, Any]) -> str:
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "latest.json").write_text(json.dumps(results, indent=2, default=str))
    table = render(results)
    (RESULTS / "latest.md").write_text(table + "\n")
    return table


def update_readme(table: str, readme: Path = README) -> None:
    """Replace the text between the eval-results markers with `table`, so the README's
    numbers always come from a real run instead of being typed by hand."""
    text = readme.read_text()
    if START not in text or END not in text:
        raise SystemExit(f"{readme} has no {START} ... {END} markers")
    before, rest = text.split(START, 1)
    _, after = rest.split(END, 1)
    readme.write_text(f"{before}{START}\n{table}\n{END}{after}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Print the latest eval results")
    parser.add_argument("--update-readme", action="store_true", help="also write them into README.md")
    args = parser.parse_args()
    table = render(json.loads((RESULTS / "latest.json").read_text()))
    print(table)
    if args.update_readme:
        update_readme(table)
        print(f"\nUpdated {README}.")


if __name__ == "__main__":
    main()
