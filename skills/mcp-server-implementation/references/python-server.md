# Python MCP server: official SDK v2 (`mcp` 2.x)

Every snippet was run against `mcp` 2.4 on 2026-12-23. Pin `mcp>=2.2,<3` (2.4 and
later need Python 3.11). Docs: <https://py.sdk.modelcontextprotocol.io/>, index for
agents at `/llms.txt`. Concepts here overlap Anthropic's `mcp-builder` skill
(Apache-2.0), rewritten and re-verified.

**Contents:** [Server](#server) · [What the SDK does with a tool](#what-the-sdk-does-with-a-tool) ·
[Errors](#errors) · [Asking the user](#asking-the-user) ·
[Resources and prompts](#resources-and-prompts) · [Serving over HTTP](#serving-over-http) ·
[Testing in memory](#testing-in-memory) · [From v1 to v2](#from-v1-to-v2) · [Checklist](#checklist)

## Server

```python
# server.py
import logging
import os
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

import httpx  # your own dependency: v2 does not bring it in
from pydantic import BaseModel, Field

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

log = logging.getLogger("tickets")  # MCPServer sends logging to stderr; never print()


class Ticket(BaseModel):
    id: str
    title: str
    status: str


class TicketPage(BaseModel):
    items: list[Ticket]
    has_more: bool
    next_cursor: str | None = None


@dataclass
class AppContext:
    http: httpx.AsyncClient


@asynccontextmanager
async def lifespan(server: MCPServer):
    """Runs once per process: one shared client, closed cleanly."""
    async with httpx.AsyncClient(base_url=os.environ["TICKETS_API_URL"], timeout=20) as http:
        yield AppContext(http=http)


mcp = MCPServer(
    "tickets",
    version="1.0.0",
    instructions="Search before creating a ticket, to avoid duplicates.",
    lifespan=lifespan,
)


async def call_api(http: httpx.AsyncClient, path: str, **params) -> dict:
    """The one place that turns upstream failures into recovery instructions."""
    try:
        r = await http.get(path, params={k: v for k, v in params.items() if v is not None})
        r.raise_for_status()
    except httpx.TimeoutException:
        raise ToolError("The ticket API timed out. Retry once, or narrow the query.") from None
    except httpx.HTTPStatusError as e:
        hint = {
            404: "Not found. Call tickets_search to list valid IDs.",
            429: "Rate limited. Wait 30 seconds before the next call.",
        }.get(e.response.status_code, "The ticket API failed. Tell the user; do not retry.")
        raise ToolError(hint) from None
    return r.json()


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
async def tickets_search(
    ctx: Context[AppContext],
    query: Annotated[str, Field(description="Words from the title or body", min_length=2)],
    status: Literal["open", "closed", "any"] = "open",
    limit: Annotated[int, Field(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Field(description="next_cursor of the previous page")] = None,
) -> TicketPage:
    """Search tickets by free text. Use when the user asks to find, list or look up
    tickets. Not for creating tickets (tickets_create). Newest first."""
    http = ctx.request_context.lifespan_context.http
    return TicketPage(**await call_api(http, "/tickets", q=query, status=status, limit=limit, cursor=cursor))


@mcp.tool()
async def tickets_export(ctx: Context, project: str) -> str:
    """Export a project's tickets. Takes up to a minute; reports progress."""
    for step in range(1, 4):
        await ctx.report_progress(step, 3)  # a no-op when the client did not ask
    return f"exported {project}"


if __name__ == "__main__":
    if "TICKETS_API_URL" not in os.environ:
        sys.exit("TICKETS_API_URL is required, e.g. https://tickets.example.com/api")
    mcp.run()  # stdio
```

Register it in Claude Code with
`claude mcp add tickets -- uv run --directory /abs/path python server.py`
(HTTP: `claude mcp add --transport http tickets http://localhost:8000/mcp`).

## What the SDK does with a tool

- **Schema** comes from the type hints, the docstring is the description, and `ctx`
  is invisible to the model.
- **Keep parameters flat.** `async def search(args: SearchArgs)` advertises one
  required property called `args`, so the model must send `{"args": {...}}`.
- Out-of-range and wrong-typed values are refused before your function runs, as an
  `isError` result the model can read. *Unknown* argument names are dropped silently.
- **Structured output** comes from the return type: a Pydantic model, TypedDict,
  dataclass or `dict[str, Any]` yields `outputSchema` + `structuredContent` + the JSON
  text. A bare `-> dict` yields text only. `-> str` is wrapped as `{"result": ...}`.
- `def` tools run on a worker thread, `async def` tools on the event loop: a blocking
  call inside `async def` stalls every other request.

## Errors

| You do | The model gets | The server log gets |
| --- | --- | --- |
| `raise ToolError("Not found. Call tickets_search ...")` | `isError`, `Error executing tool <name>: <your text>` | one INFO line |
| any other exception | `isError`, only `Error executing tool <name>` | ERROR with traceback |
| `raise MCPError(code=..., message=...)` | nothing; the host gets a JSON-RPC error | - |
| `return "Error: ..."` | a **successful** result with that text | - |

Use `ToolError` for anything a smarter call could avoid, `MCPError` only when the
request itself must be refused. Do not hand-build `{"isError": true}` dicts.

## Asking the user

`Resolve` fills a parameter from your function, invisibly to the model. When that
function returns `Elicit`, the SDK asks the user, over a retry on current clients and
over a live request on 2025 ones:

```python
from mcp.server.mcpserver import Elicit, Resolve


class Confirm(BaseModel):
    confirm: bool


async def confirm_delete(project_id: str) -> Elicit[Confirm]:
    return Elicit(f"Delete project {project_id}? This cannot be undone.", Confirm)


@mcp.tool(annotations=ToolAnnotations(destructive_hint=True))
async def projects_delete(
    project_id: str, answer: Annotated[Confirm, Resolve(confirm_delete)]
) -> str:
    """Delete a project after the user confirms."""
    if not answer.confirm:
        return "Not deleted: the user said no."
    return f"Deleted {project_id}."
```

- Declining or cancelling never reaches the body; the model gets an `isError`.
- A client without elicitation gets `-32021`. Offer another path if that matters.
- The resolver runs again on every round: build the question only from the tool's
  arguments, with no timestamps or random ids, and no side effects.
- `ctx.elicit()` works on 2025 connections only and fails on current ones.

## Resources and prompts

```python
from mcp.server.mcpserver.exceptions import ResourceNotFoundError


@mcp.resource("tickets://{ticket_id}", mime_type="application/json")
async def ticket(ticket_id: str) -> str:
    if not ticket_id.startswith("T-"):
        raise ResourceNotFoundError(f"No ticket {ticket_id}")  # -32602 with the URI
    return "{}"


@mcp.prompt()
def investigate_incident(service: str) -> str:
    """SOP: triage an incident end to end."""
    return f"Check {service} alerts, then recent deploys, then error logs."
```

## Serving over HTTP

```python
from mcp.server.mcpserver import RequestStateSecurity
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import PlainTextResponse

mcp = MCPServer(
    "tickets",  # same name on every replica: it is part of the requestState seal
    request_state_security=RequestStateSecurity(keys=[os.environ["REQUEST_STATE_KEY"]]),
)


@mcp.custom_route("/health/live", methods=["GET"])  # never authenticated
async def live(_: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


app = mcp.streamable_http_app(
    stateless_http=True,  # only affects 2025 clients: no sessions for them either
    transport_security=TransportSecuritySettings(
        allowed_hosts=["mcp.example.com", "mcp.example.com:*"],
        allowed_origins=["https://app.example.com"],  # browsers only
    ),
)  # uvicorn server:app --workers 4
```

- Without `transport_security` the app accepts localhost only: every request to a
  real hostname gets `421 Invalid Host header`, and the reason is only in the server
  log. With `host="0.0.0.0"` and no `transport_security` it accepts **every** Host
  and Origin. Always pass the allowlist.
- `REQUEST_STATE_KEY` needs 32+ bytes, shared by all workers. The default key is
  random per process, so `Resolve` tools fail with `Invalid or expired requestState`
  whenever the retry lands on another worker.
- `stateless_http=False` (the default) keeps 2025 clients' sessions in process
  memory: more than one worker then needs sticky routing for them.
- Behind a TLS proxy run uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy>`.
- Every request already emits an OpenTelemetry span; it goes nowhere until you install
  an exporter. Tokens: `mcp-server-auth`.

## Testing in memory

```python
import asyncio
from mcp import Client
from server import mcp


async def main():
    async with Client(mcp) as client:  # speaks 2026-07-28; mode="legacy" for 2025
        result = await client.call_tool("tickets_search", {"query": "db", "limit": 500})
        assert result.is_error and "less than or equal to 50" in result.content[0].text


asyncio.run(main())
```

## From v1 to v2

| v1 | v2 |
| --- | --- |
| `from mcp.server.fastmcp import FastMCP` | `from mcp.server import MCPServer` |
| `mcp.server.fastmcp.exceptions.ToolError` | `mcp.server.mcpserver.exceptions.ToolError` |
| `FastMCP("x", port=9000, stateless_http=True)` | the same options on `mcp.run(...)` / `streamable_http_app(...)` |
| `result.isError`, `tool.inputSchema` | `result.is_error`, `tool.input_schema` |
| `McpError` | `MCPError` |
| `ctx.elicit(...)`, `ctx.info(...)` | `Resolve` + `Elicit`; standard `logging` |
| exception text reaches the model | only `ToolError` text does |
| lifespan per session | once per process |

Guide: <https://py.sdk.modelcontextprotocol.io/migration/>. Staying on v1: pin
`mcp>=1.30,<2` and keep the v1 imports; its docs live under `/v1/`.

## Checklist

- [ ] `mcp>=2.2,<3` pinned; official SDK, not third-party `fastmcp`; HTTP client declared
- [ ] flat, constrained parameters; docstring says when to use and when not
- [ ] expected failures raise `ToolError` with the next step; nothing returns an error string
- [ ] one shared client from the lifespan, with timeouts; no blocking call in `async def`
- [ ] no stdout writes (`scripts/check_stdio_hygiene.py`)
- [ ] HTTP: `allowed_hosts`, `allowed_origins`, shared `REQUEST_STATE_KEY`
- [ ] every tool and one error path each called through `Client(mcp)` or the Inspector
