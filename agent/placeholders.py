"""Placeholder resolution.  ── [YOU WRITE] ──

The planner can't know ids that don't exist yet, so it writes references:

    step 0: create_event(name="DevSummit", ...)        -> result {"id": "e1", ...}
    step 1: add_speaker(event_id="$step0.id", ...)      -> result {"id": "s1", ...}
    step 2: add_session(event_id="$step0.id", speaker_id="$step1.id", ...)

Before calling a tool, the executor resolves those references against the results of
steps that already ran.
"""

import re
from typing import Any

# A whole string that is exactly "$step<N>.<field>", e.g. "$step0.id" or "$step12.full_name".
PLACEHOLDER = re.compile(r"^\$step(\d+)\.(\w+)$")


class PlaceholderError(ValueError):
    """A reference can't be resolved: unknown/unfinished step, or missing field."""


def resolve_placeholders(args: dict[str, Any], results: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """Return a copy of `args` with every placeholder replaced by the referenced value.

    Args:
        args:    tool arguments from the plan, possibly containing placeholders.
        results: step index -> that step's result dict, ONLY for steps that finished
                 successfully, e.g. {0: {"id": "e1", "name": "DevSummit"}}.

    Rules:
      1. A value that is a string matching PLACEHOLDER *exactly* is replaced by
         results[N][field]. The replacement keeps its type (it need not be a string).
      2. Strings that merely *contain* a placeholder ("Talk by $step1.full_name") are
         left unchanged. Only exact matches are references.
      3. Recurse into nested dicts and lists; anything that isn't a str, dict or list
         is returned as-is.
      4. If step N has no entry in `results`, raise PlaceholderError.
         If results[N] has no key `field`, raise PlaceholderError.
         Make the message useful: it is shown to the planner when replanning.
      5. Never mutate `args` (it lives in the plan, which is checkpointed state).

    Tests: tests/test_placeholders.py  ->  uv run pytest tests/test_placeholders.py
    """

    def resolve(value: Any) -> Any:
        if isinstance(value, str):
            match = PLACEHOLDER.match(value)
            if match is None:
                return value  # plain text, or text that only *contains* a placeholder
            step, field = int(match.group(1)), match.group(2)
            if step not in results:
                raise PlaceholderError(
                    f"{value}: step {step} has no result (it hasn't run yet, failed, or doesn't exist)"
                )
            if field not in results[step]:
                available = ", ".join(sorted(results[step])) or "none"
                raise PlaceholderError(
                    f"{value}: step {step}'s result has no field '{field}' (available: {available})"
                )
            return results[step][field]
        if isinstance(value, dict):
            return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [resolve(item) for item in value]
        return value

    return resolve(args)


def find_references(value: Any) -> set[int]:
    """All step indexes referenced anywhere in `value`. Used to validate plans."""
    if isinstance(value, str):
        m = PLACEHOLDER.match(value)
        return {int(m.group(1))} if m else set()
    if isinstance(value, dict):
        return set().union(*(find_references(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(find_references(v) for v in value)) if value else set()
    return set()
