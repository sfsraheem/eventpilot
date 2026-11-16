"""Per-node latency: every graph node is wrapped so it logs how long it took."""

import inspect
import logging
import time
from collections.abc import Callable
from typing import Any

from langgraph.errors import GraphBubbleUp

log = logging.getLogger("eventpilot.nodes")


def timed(name: str, node: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a graph node (sync or async) to log `node_finished` with its duration.

    `status` is "ok", "interrupted" (interrupt() paused the graph for approval: that is
    an exception LangGraph raises on purpose, so it is re-raised untouched) or "error".
    """
    is_async = inspect.iscoroutinefunction(node)

    async def wrapper(state: Any) -> Any:
        started = time.perf_counter()
        status = "ok"
        try:
            return await node(state) if is_async else node(state)
        except GraphBubbleUp:
            status = "interrupted"
            raise
        except Exception:
            status = "error"
            raise
        finally:
            log.info("node_finished", extra={
                "node": name, "ms": round((time.perf_counter() - started) * 1000, 1), "status": status,
                "run_id": state.get("run_id") if isinstance(state, dict) else None,
            })

    wrapper.__name__ = getattr(node, "__name__", name)
    return wrapper
