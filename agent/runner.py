"""Agent service: start runs over HTTP, stream progress over WebSocket (SPEC §10).

    uv run uvicorn agent.runner:app --port 8100      ->  http://localhost:8100

    POST /agent/runs                         {"request": "..."} -> {"thread_id", "run_id"}
    WS   /agent/runs/{thread_id}/stream      events (history is replayed on connect)
    GET  /agent/runs/{thread_id}             current status, from the checkpoint
    POST /agent/runs/{thread_id}/approve     resume a run waiting for approval
    POST /agent/runs/{thread_id}/reject      {"reason": "..."}
    POST /agent/runs/{thread_id}/resume      continue a run that stopped mid-way (crash/restart)

The service builds ONE graph at startup (one MCP session in "agent" mode, one Postgres
checkpointer, one LLM client) and every run shares it: a compiled graph keeps no
per-run state, which lives in the checkpointer under the run's thread_id.

Each run segment (start, or resume after approval) is a background task that streams
the graph until it pauses at interrupt() or finishes. While paused, the run exists only
in Postgres, so a run waiting for approval survives a restart of this service.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket, status
from fastapi.responses import FileResponse, JSONResponse
from langgraph.types import Command
from pydantic import BaseModel, Field

from agent.config import Limits
from agent.events import to_events
from agent.graph import run_config
from observability.run_logger import RunLogger

log = logging.getLogger("eventpilot.runner")
INDEX_HTML = Path(__file__).resolve().parents[1] / "static" / "index.html"
STREAM_MODES = ["tasks", "updates", "custom"]
TERMINAL_EVENTS = {"awaiting_approval", "completed", "failed"}  # published last (see _drive)


class RunError(Exception):
    def __init__(self, status_code: int, error: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code, self.error, self.detail = status_code, error, detail


class RunHub:
    """Fan-out for one run's events. Keeps the history so a client that connects late
    (or reconnects) gets every event from the start."""

    def __init__(self, thread_id: str) -> None:
        self.thread_id = thread_id
        self.history: list[dict[str, Any]] = []
        self._subscribers: set[asyncio.Queue] = set()

    def publish(self, type_: str, data: dict[str, Any]) -> dict[str, Any]:
        event = {"type": type_, "thread_id": self.thread_id, "seq": len(self.history) + 1,
                 "ts": datetime.now(timezone.utc).isoformat(), "data": data}
        self.history.append(event)
        for queue in self._subscribers:
            queue.put_nowait(event)
        return event

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        for event in self.history:
            queue.put_nowait(event)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)


class RunManager:
    def __init__(self, graph: Any, limits: Limits, logger: RunLogger | None = None) -> None:
        self._graph, self._limits, self._logger = graph, limits, logger
        self.hubs: dict[str, RunHub] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def hub(self, thread_id: str) -> RunHub:
        return self.hubs.setdefault(thread_id, RunHub(thread_id))

    def busy(self, thread_id: str) -> bool:
        task = self._tasks.get(thread_id)
        return task is not None and not task.done()

    async def start(self, request: str) -> dict[str, str]:
        thread_id = str(uuid.uuid4())
        run_id = (await asyncio.to_thread(self._logger.start_run, thread_id, request, "human")
                  if self._logger else str(uuid.uuid4()))
        self.hub(thread_id)
        self._launch(thread_id, {"request": request, "run_id": run_id, "approval_policy": "human"})
        return {"thread_id": thread_id, "run_id": run_id}

    async def decide(self, thread_id: str, decision: dict[str, str]) -> None:
        """Approve or reject the plan a run is waiting on."""
        await self._continue(thread_id, "awaiting_approval", Command(resume=decision))

    async def resume(self, thread_id: str) -> None:
        """Continue a run that stopped mid-way (the process died while it was running)."""
        await self._continue(thread_id, "interrupted", None)

    async def _continue(self, thread_id: str, expected: str, graph_input: Any) -> None:
        async with self._locks.setdefault(thread_id, asyncio.Lock()):  # one decision at a time
            if self.busy(thread_id):
                raise RunError(409, "run_busy", "the run is still working")
            snapshot = await self.snapshot(thread_id)
            if snapshot["status"] != expected:
                raise RunError(409, f"not_{expected}", f"run is {snapshot['status']}, not {expected}")
            self._launch(thread_id, graph_input)

    def _launch(self, thread_id: str, graph_input: Any) -> None:
        self._tasks[thread_id] = asyncio.create_task(self._drive(thread_id, graph_input))

    async def _drive(self, thread_id: str, graph_input: Any) -> None:
        """Run one segment. Terminal events (awaiting_approval, completed, failed) are held
        back and published as the very last thing this task does, so a client that reacts
        to one (approving instantly, or asking for the status) always finds a settled run.
        Publishing them mid-stream let an instant approval see "running" and get a 409."""
        hub = self.hub(thread_id)
        config = run_config(thread_id, self._limits)
        held: list[dict[str, Any]] = []
        try:
            async for mode, chunk in self._graph.astream(graph_input, config, stream_mode=STREAM_MODES):
                for event in to_events(mode, chunk):
                    if event["type"] in TERMINAL_EVENTS:
                        held.append(event)
                    else:
                        hub.publish(event["type"], event["data"])
            state = await self._graph.aget_state(config)
            if not state.next and self._logger and state.values.get("run_id"):
                await asyncio.to_thread(self._logger.finish_run, state.values["run_id"], state.values)
        except asyncio.CancelledError:
            raise  # service shutting down: the checkpoint keeps the run; resume later
        except Exception as exc:
            log.exception("run %s crashed", thread_id)
            held = [{"type": "failed", "data": {"outcome": "error", "summary": None,
                                                "error": f"{type(exc).__name__}: {exc}"}}]
        for event in held:  # last statement: no await after this, so the task is done next
            hub.publish(event["type"], event["data"])

    async def snapshot(self, thread_id: str) -> dict[str, Any]:
        """Where a run is, read from the checkpoint (works after a restart)."""
        state = await self._graph.aget_state(run_config(thread_id, self._limits))
        if not state.values:
            if thread_id in self.hubs:  # just started; first checkpoint not written yet
                return {"thread_id": thread_id, "run_id": None, "status": "starting", "request": None,
                        "steps": [], "approval": None, "summary": None, "dropped_requirements": []}
            raise RunError(404, "not_found", f"no run with thread_id {thread_id}")
        values = state.values
        if self.busy(thread_id):
            status_ = "running"
        elif state.interrupts:
            status_ = "awaiting_approval"
        elif not state.next:
            status_ = values.get("outcome") or "finished"
        else:
            status_ = "interrupted"  # stopped between nodes: needs /resume
        return {
            "thread_id": thread_id,
            "run_id": values.get("run_id"),
            "status": status_,
            "request": values.get("request"),
            "steps": [{"index": s.index, "tool": s.tool, "args": s.args, "status": s.status}
                      for s in values.get("plan", [])],
            "approval": state.interrupts[0].value if state.interrupts else None,
            "summary": values.get("summary"),
            "dropped_requirements": values.get("dropped_requirements", []),
        }

    async def shutdown(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)


ManagerFactory = Callable[[], AbstractAsyncContextManager[RunManager]]


@asynccontextmanager
async def production_manager() -> AsyncIterator[RunManager]:
    """The real wiring: MCP (agent mode) + Postgres checkpointer + Claude."""
    from agent.checkpoint import postgres_checkpointer
    from agent.config import get_agent_settings
    from agent.graph import build_graph
    from agent.llm import get_chat_model
    from agent.tools import load_schema_doc, load_tool_specs, make_tool_caller, mcp_session
    from app.config import get_settings
    from app.db import SessionLocal

    from observability.logging import configure_logging
    from observability.tracing import configure_langsmith

    configure_logging()
    configure_langsmith()
    settings = get_agent_settings()
    limits = settings.limits()
    logger = RunLogger(SessionLocal)
    async with mcp_session("agent", settings.event_api_url) as session, \
            postgres_checkpointer(get_settings().database_url) as checkpointer:
        graph = build_graph(
            llm=get_chat_model(settings), tools=await load_tool_specs(session),
            schema_doc=await load_schema_doc(session), call_tool=make_tool_caller(session),
            checkpointer=checkpointer, limits=limits, model=settings.llm_model, logger=logger)
        manager = RunManager(graph, limits, logger)
        try:
            yield manager
        finally:
            await manager.shutdown()


class StartRun(BaseModel):
    request: str = Field(min_length=1, max_length=4000)


class Reject(BaseModel):
    reason: str = Field(default="rejected in the UI", max_length=500)


def create_app(manager_factory: ManagerFactory = production_manager) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with manager_factory() as manager:
            app.state.manager = manager
            yield

    app = FastAPI(title="EventPilot Agent", lifespan=lifespan)

    @app.exception_handler(RunError)
    async def _run_error(_: Request, exc: RunError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.error, "detail": exc.detail})

    def manager(request: Request) -> RunManager:
        return request.app.state.manager

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(INDEX_HTML, media_type="text/html")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/agent/runs", status_code=status.HTTP_202_ACCEPTED)
    async def start_run(body: StartRun, request: Request) -> dict[str, str]:
        return await manager(request).start(body.request)

    @app.get("/agent/runs/{thread_id}")
    async def get_run(thread_id: str, request: Request) -> dict[str, Any]:
        return await manager(request).snapshot(thread_id)

    @app.post("/agent/runs/{thread_id}/approve", status_code=status.HTTP_202_ACCEPTED)
    async def approve(thread_id: str, request: Request) -> dict[str, str]:
        await manager(request).decide(thread_id, {"action": "approve"})
        return {"status": "resumed"}

    @app.post("/agent/runs/{thread_id}/reject", status_code=status.HTTP_202_ACCEPTED)
    async def reject(thread_id: str, request: Request, body: Reject | None = None) -> dict[str, str]:
        reason = (body or Reject()).reason
        await manager(request).decide(thread_id, {"action": "reject", "reason": reason})
        return {"status": "resumed"}

    @app.post("/agent/runs/{thread_id}/resume", status_code=status.HTTP_202_ACCEPTED)
    async def resume(thread_id: str, request: Request) -> dict[str, str]:
        await manager(request).resume(thread_id)
        return {"status": "resumed"}

    @app.websocket("/agent/runs/{thread_id}/stream")
    async def stream(ws: WebSocket, thread_id: str) -> None:
        runs: RunManager = ws.app.state.manager
        await ws.accept()
        hub = runs.hubs.get(thread_id)
        if hub is None:  # e.g. the service restarted: start from the checkpoint
            try:
                snapshot = await runs.snapshot(thread_id)
            except RunError as exc:
                await ws.close(code=4404, reason=exc.detail[:120])
                return
            hub = runs.hub(thread_id)
            hub.publish("snapshot", snapshot)
        queue = hub.subscribe()
        receiver = asyncio.create_task(ws.receive())  # completes when the client disconnects
        try:
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
                if receiver in done:
                    getter.cancel()
                    if receiver.result().get("type") == "websocket.disconnect":
                        break
                    receiver = asyncio.create_task(ws.receive())  # ignore client messages
                    continue
                await ws.send_json(getter.result())
        finally:
            receiver.cancel()
            hub.unsubscribe(queue)

    return app


app = create_app()
