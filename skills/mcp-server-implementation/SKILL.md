---
name: mcp-server-implementation
description: Implements MCP servers with the official TypeScript or Python SDK - tools/resources/prompts, stdio and Streamable HTTP transports, the initialize handshake, isError vs protocol errors, progress and cancellation. Use to build, code, scaffold or debug an MCP server, or when one crashes, disconnects after initialize, or breaks because something printed to stdout. Not for OAuth, evals, or hosting.
---

# mcp-server-implementation

Write the MCP server code: SDK setup, primitives, transport, errors, protocol
behavior. The failure this fixes: most published examples show the v1 SDKs and
the 2025 handshake protocol. Both were superseded on 2026-07-28, and v1 Python
code does not even import on a fresh `pip install mcp`.

Targets spec revision **2026-07-28** and the **v2** SDKs (verified 2026-12-23:
TypeScript `@modelcontextprotocol/server` 2.6, Python `mcp` 2.4). If months have
passed, check <https://modelcontextprotocol.io/specification/latest> first.

## When NOT to use

- Deciding what tools/resources/prompts to expose → `mcp-server-design` (do it
  first; coding an undesigned surface produces API-wrapper servers).
- OAuth/token validation → `mcp-server-auth`. Threats/hardening →
  `mcp-server-security`. Evals/Inspector deep-dives → `mcp-server-testing`.
  Hosting/packaging/registry → `mcp-server-deployment`.
- Building MCP *clients*/hosts, or generic non-MCP servers.

## Workflow

### 1. Preconditions

Surface designed (tool list, schemas, descriptions; else apply
`mcp-server-design`). TypeScript and Python are covered here; C#, Go, Rust, Ruby
and Swift are Tier 1 SDKs too. Pick the transport by deployment target: **stdio**
for a local subprocess of one client, **Streamable HTTP** for anything remote or
multi-client. One server factory can serve both.

### 2. Pick the SDK line, and pin it

| Project | TypeScript | Python |
| --- | --- | --- |
| New server: **v2** | `npm i @modelcontextprotocol/server@^2.3 zod@^4.2` | `uv add "mcp[cli]>=2.2,<3"` (Python 3.11+ from 2.4) |
| Already on v1 | `@modelcontextprotocol/sdk@^1.32` | `mcp>=1.30,<2` |

- The lower bounds are security floors: older releases of either line have
  published advisories (cross-client response leaks, unbounded sessions, tokens
  for another service accepted).
- `@modelcontextprotocol/sdk` in `package.json`, or `mcp.server.fastmcp` in the
  code, means v1. Say once that v2 is the stable line and v1 gets fixes only, then
  stay on v1 unless the user wants to migrate. Never mix the two in one project.
- `No module named 'mcp.server.fastmcp'` = v1 code on a v2 install: pin `<2` or
  port it (`FastMCP` is now `MCPServer`).
- The third-party `fastmcp` package is a different project with a similar API.
- Never launch servers with unpinned `npx package@latest`: one dependency that
  starts printing a banner to stdout kills every stdio install downstream.

### 3. Build shared infrastructure first

One API client with timeouts at module scope (or in the Python lifespan), one
error mapper (404/403/429/timeout → specific, recovery-oriented strings), shared
pagination helpers; then register tools against them. Per-tool copies are the main
source of inconsistent agent-facing behavior. All I/O async. Validate env config
at startup and exit non-zero with a clear message when something is missing.

### 4. Register primitives

Complete, executed examples: `references/typescript-server.md`,
`references/python-server.md`. The load-bearing rules:

- **TypeScript**: a `createServer()` factory that returns a **new** `McpServer` on
  every call, with everything registered inside it via `registerTool` /
  `registerResource` / `registerPrompt` and zod object schemas
  (`z.strictObject({...})` rejects unknown arguments). The HTTP handler calls the
  factory per request; a shared instance has leaked one client's answers to another.
- **Python**: `MCPServer(name)` with `@mcp.tool()`, `@mcp.resource("scheme://{x}")`,
  `@mcp.prompt()`. Give tools **flat** parameters (`Annotated[int, Field(ge=1)]`).
  A single Pydantic-model parameter nests every argument under its name.
- Declare only capabilities you implement. `tools/list` must not vary per
  connection (it may vary by the caller's authorization); return it in a stable
  order so clients can cache it.

### 5. Wire the transport

**stdio**: `serveStdio(createServer)` / `mcp.run()`. THE RULE: **nothing but MCP
messages on stdout, ever.** One stray `print()` / `console.log()` / dependency
banner corrupts framing; works-in-terminal-fails-in-client is the signature. Log
to stderr. Gate it:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/check_stdio_hygiene.py" src/
```

**Streamable HTTP**: `createMcpHandler(createServer)` behind your framework /
`mcp.run(transport="streamable-http")`. Every request is one self-contained POST:
no `initialize`, no `Mcp-Session-Id`, no GET stream. The SDK checks the version and
`Mcp-Method`/`Mcp-Name` headers; you own these:

- `Host` and `Origin` checks (bad `Origin` → **403**, the DNS-rebinding defense).
  Both SDKs arm them for localhost only. Python answers any other `Host` with `421`
  until you allowlist it, and with `host="0.0.0.0"` it drops both checks silently.
  The bare TypeScript handler checks nothing: mount it through
  `createMcpExpressApp({ host, allowedHosts })`.
- Bind `127.0.0.1` for local servers.
- Clients on 2025 revisions still connect: both SDKs serve them from the same
  endpoint. What that costs, and the wire contract: `references/streamable-http.md`.
- Old HTTP+SSE (two endpoints, 2024-11-05) is deprecated; the TypeScript v2 server
  does not serve it at all. Migrate.

### 6. Error semantics: two distinct layers

- **Protocol errors** (JSON-RPC error, e.g. `-32602`): unknown tool, malformed
  request. The model never sees them.
- **Execution errors**: a normal result with `isError: true` and a recovery
  message. The *model* reads it and self-corrects. Bad argument values belong here.

What an exception does differs per SDK, and both surprise people:

| In a tool you... | TypeScript | Python |
| --- | --- | --- |
| signal a failure on purpose | `return { isError: true, content }` | `raise ToolError("...")` |
| let any other exception escape | its raw `message` goes **to the model** (hosts, SQL, users leak) | the model sees only `Error executing tool <name>`, so the recovery hint is lost |

So catch and rewrite in both. In Python never *return* an error string: it counts
as success.

### 7. Structured output

Declare `outputSchema` (TypeScript) or a typed return (Pydantic model, TypedDict,
dataclass; a bare `-> dict` produces no schema). Return `structuredContent` plus
the same data as text; Python does it for you. Use it only on tools whose output is
always JSON, because every successful result then has to match the schema.

### 8. Long-running work

Clients time out and serverless platforms cap requests at tens of seconds. For slow tools:

- Report progress (Python `ctx.report_progress(n, total)`; TypeScript
  `ctx.mcpReq.notify` with the request's `progressToken`). Values must increase.
- Stop on cancellation: pass `ctx.mcpReq.signal` to your I/O. Over HTTP a client
  disconnect **is** the cancellation; there is no resume.
- Minutes or longer: return a job id from one tool and poll it with another; works
  in every client. The **tasks** extension (`io.modelcontextprotocol/tasks`) does
  this in the protocol, but it is optional, experimental in the TypeScript SDK and
  absent from the Python one: check that your target clients declare it.

### 9. Asking the user mid-call

The server can no longer call the client. A tool *returns* the question
(`resultType: "input_required"`) and the client retries the call with the answer.
Use the SDK helpers, which also serve 2025 clients: Python
`Annotated[T, Resolve(fn)]` with `Elicit(...)`; TypeScript `inputRequired(...)` +
`acceptedContent(...)`. `ctx.elicit()` / `elicitInput` fail on current connections.

- The handler **runs again** on the retry: no side effect before the answer is in.
- A client that did not declare elicitation gets `-32021`; many do not. If those
  clients matter, confirm in two calls: the first returns a summary and a one-time
  token, the second needs it. A bare `confirm: true` the model just fills in itself.
- `requestState` comes back from the client: sign it, and share the key across
  instances. Never collect secrets in a form; use URL mode.
- Roots, sampling and protocol logging are **deprecated**: use tool parameters, your
  own LLM API call, and stderr/OpenTelemetry.

### 10. State across calls

There are no protocol sessions. Return an explicit handle from one tool
(`basket_id`) and take it as an argument in the next: random, expiring, checked
against the caller every time, its lifetime stated in the creating tool's
description. An unknown handle is an `isError` that says how to get a new one.

### 11. Verify

Build passes and the server starts; then exercise every tool, including one error
path each:

```bash
npx @modelcontextprotocol/inspector@2 --cli node dist/index.js --protocol-era modern --method tools/list
npx @modelcontextprotocol/inspector@2 --cli node dist/index.js --protocol-era modern \
  --method tools/call --tool-name tickets_search --tool-arg query=db   # exit 5 = isError
```

The Inspector defaults to the 2025 handshake, so without `--protocol-era modern`
you test the old path only. Full methodology: `mcp-server-testing`.

## Output spec

A running server: pinned v2 SDK (or v1 at its security floor, said out loud);
shared client/error/pagination infra; primitives registered with current APIs;
stdio hygiene script clean, or HTTP endpoint with Host/Origin checks; failures as
`isError` with recovery text and no leaked internals; env-validated config; every
tool called through the Inspector in the modern era.

## Gotchas

- **Python v2 no longer installs `httpx`** (it moved to `httpx2`): add your own HTTP
  client as a direct dependency or the import fails on a clean machine.
- Python drops unknown arguments silently on flat parameters; a misspelled optional
  argument looks like it was ignored. TypeScript `z.strictObject` rejects it.
- Transport options (`host`, `port`, `stateless_http`) go to `mcp.run()`; on the
  `MCPServer(...)` constructor they are a `TypeError`.
- TypeScript v2 needs zod **4.2+**, and `z.strictObject` replaces `.strict()`.
- stdio servers inherit the *client's* environment: a bare `python` or a missing
  `PATH` entry fails only inside GUI clients. Use absolute paths.
- Empty result sets still need a result: "no tickets matched; try a shorter query".
- Resource-not-found is `-32602` now, not `-32002`.

## Pointers

- `references/python-server.md`: a complete v2 server, asking the user, HTTP
  serving, v1 → v2 map. Read it before writing Python.
- `references/typescript-server.md`: the same for TypeScript. Read it before
  writing TypeScript.
- `references/streamable-http.md`: the wire contract (headers, status codes,
  `_meta`, subscriptions, caching), what 2025 clients still need, moving off SSE.
  Read it for HTTP, for debugging 4xx, or when not using an SDK.
- `scripts/check_stdio_hygiene.py`: finds stdout writes in Python/JS/TS sources;
  non-zero exit on findings or when nothing was scanned.
