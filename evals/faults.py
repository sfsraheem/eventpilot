"""Fault injection for evals: wraps the agent's tool caller, so the production API and
MCP server carry no test hooks.

  when: before -> return the error without calling (the request "never left")
  when: after  -> make the real call (the API commits), then return the error
                  (the "write committed, response lost" case)

`fired` counts injected faults, so a case can assert its fault actually happened (a
case whose fault never fires would pass vacuously). `reached` counts calls that
really got to the API.
"""

from collections import Counter
from typing import Any

from agent.tools import ToolCaller, ToolOutcome


class FaultInjector:
    def __init__(self, inner: ToolCaller, rules: list[dict[str, Any]] | None = None) -> None:
        self._inner = inner
        self._rules = [dict(r, remaining=r.get("times", 1)) for r in (rules or [])]
        self.fired: Counter[str] = Counter()
        self.reached: Counter[str] = Counter()

    async def __call__(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        rule = next((r for r in self._rules if r["tool"] == name and r["remaining"] > 0), None)
        if rule is None:
            self.reached[name] += 1
            return await self._inner(name, args)
        rule["remaining"] -= 1
        self.fired[name] += 1
        if rule.get("when", "before") == "after":
            self.reached[name] += 1
            await self._inner(name, args)
        return ToolOutcome(ok=False, error=dict(rule["error"]))
