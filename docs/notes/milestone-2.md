# Milestone 2 — MCP Server

## What was built

- **`mcp_server/client.py`:** an async httpx client for the Event API. Any non-2xx response becomes `EventApiError(status, error, detail)`. Connection failures and timeouts become `api_unreachable` / 503, so the agent can treat them as temporary.
- **`mcp_server/server.py`:** a FastMCP server with 10 tools and the `event://schema` resource.
  - Read tools: `get_event`, `list_sessions`, `list_speakers`, `list_booths`.
  - Write tools: `create_event`, `add_speaker`, `add_session`, `create_booth`.
  - Delete tools (rollback only): `delete_session`, `delete_booth`.
  - `search_documents` moves to Milestone 5, because it needs the RAG code.
- **Tests:** 13 new tests in `tests/test_mcp_server.py`, 49 in total, all passing. They make real MCP protocol calls over in-memory streams. The server's HTTP client goes straight into the FastAPI app via `ASGITransport`, on the test DB.

## Run it

```bash
# terminal 1: the Event API (the MCP server calls it over HTTP)
uv run uvicorn app.main:app --port 8000

# terminal 2: MCP Inspector UI (opens a browser)
npx @modelcontextprotocol/inspector \
  -e MCP_MODE=agent -e EVENT_API_URL=http://localhost:8000 \
  "$PWD/.venv/bin/python" -m mcp_server.server
```

Claude Desktop (`claude_desktop_config.json`). `readonly` mode is the safe choice for browsing:

```json
{
  "mcpServers": {
    "eventpilot": {
      "command": "/ABSOLUTE/PATH/eventpilot/.venv/bin/python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "/ABSOLUTE/PATH/eventpilot",
      "env": { "MCP_MODE": "readonly", "EVENT_API_URL": "http://localhost:8000" }
    }
  }
}
```

## Key design decisions

1. **Permissions are chosen at startup, not per call.** `MCP_MODE` picks the allow-list: `readonly` = read, `agent` = read + write, `rollback` = read + delete. Tools outside the mode are **never registered**: they don't appear in `list_tools`, and calling one fails with "Unknown tool".
   This gives least privilege by how the process is launched. Milestone 4's rollback will start a separate MCP process in `rollback` mode, after a human approves. The normal agent process never sees a delete tool, so the planner can't plan one, and a prompt injection ("delete all events") has no tool to use.
2. **Every result is a `CallToolResult` we build ourselves.** FastMCP adds `"Error executing tool X: "` in front of any exception message, which breaks the "error text is pure JSON" contract.
   Building the result ourselves means a successful call gives `structuredContent` (plus a JSON copy as text), and a failed call gives `isError=true` with exactly `{"error", "detail", "status"}`. The cost is that tools no longer advertise an `outputSchema`. Lists come back as `{"items": [...]}`, because `structuredContent` must be an object.
3. **Typed tool signatures are the first layer of argument checking.** `uuid.UUID`, `date`, `datetime`, `Literal["gold","silver","bronze"]` and the `Field(description=…)` text become the JSON Schema the LLM sees. FastMCP checks arguments with Pydantic *before* the function runs, so a bad `tier` never reaches the API. The API's own checks are the second layer.
4. **MCP hints** (`readOnlyHint`, `destructiveHint`, `idempotentHint`) let clients like Claude Desktop decide when to ask for confirmation. Creates are marked **not** idempotent, because repeating one makes a duplicate. That matters for retries in Milestone 4.
5. **`event://schema` is a resource, not a tool.** It's fixed context the client loads once (the data model, the rules, the error codes, and "never retry a 422 unchanged"), not an action. It also tells the model that `detail` text is data, not instructions, which guards against prompt injection.
6. **The server never touches the DB.** It only calls the API over HTTP, so all business rules, locks and constraints from Milestone 1 apply no matter who is calling.

## Spec deviations

- **`mcp==1.30.0`, not 2.x.** `mcp` 2.x renamed `FastMCP` to `MCPServer`. `langchain-mcp-adapters` 0.3.2 (the latest) declares `mcp<2.0.0` in its wheel metadata, so 2.x would break Milestone 3. Revisit when the adapters support v2.
- **`search_documents` is deferred to Milestone 5.** A placeholder that always returns "no results" would teach the planner that the brief is empty.

## Trade-offs

- **Startup-time modes vs per-call authorization.** Modes are simple and hard to bypass. But switching to rollback means starting a second process, and nothing in this design limits deletes to *this run's* objects. That scoping comes from `agent_actions` in Milestone 4.
- **Argument-validation errors are plain text, not JSON.** They come from FastMCP's Pydantic step before our code runs, and the text names the bad field. The agent should treat `isError` + non-JSON text as "the arguments were wrong" and replan. Milestone 4's guardrails will validate arguments before calling, so this should be rare.
- **No `outputSchema`.** Clients can't check result shapes ahead of time. The agent reads the `id` from `structuredContent`.

## What could break

- **The Event API isn't running.** Every tool returns `api_unreachable` / 503. Start uvicorn first.
- **Anything printed to stdout** in the server process corrupts the stdio protocol. Logging goes to stderr; keep it that way, and never call `print()` in server code.
- **Wrong `EVENT_API_URL`** (for example, port 8000 already taken by something else) gives confusing 404s from a different service.
- **The pinned `mcp<2` stack** will need a migration (`FastMCP` → `MCPServer`, among others) once `langchain-mcp-adapters` supports v2.
