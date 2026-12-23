# TypeScript MCP server: official SDK v2 (`@modelcontextprotocol/server`)

Every snippet was compiled with `strict` and run against 2.6 on 2026-12-23. Docs:
<https://ts.sdk.modelcontextprotocol.io/v2/>, index for agents at `/v2/llms.txt`.
Concepts overlap Anthropic's `mcp-builder` skill (Apache-2.0), rewritten and
re-verified.

**Contents:** [Project setup](#project-setup) · [Server factory](#server-factory) ·
[What the SDK does with a tool](#what-the-sdk-does-with-a-tool) · [Errors](#errors) ·
[Asking the user](#asking-the-user) · [Resources and prompts](#resources-and-prompts) ·
[Entry points: stdio and HTTP](#entry-points-stdio-and-http) ·
[Self-check](#self-check) · [From v1 to v2](#from-v1-to-v2) · [Checklist](#checklist)

## Project setup

```bash
npm pkg set type=module
npm i @modelcontextprotocol/server@^2.3 zod@^4.2
npm i @modelcontextprotocol/express@^2.0.2 @modelcontextprotocol/node@^2.1 express  # HTTP only
npm i -D typescript tsx @types/node @types/express @modelcontextprotocol/client@^2.3
```

`tsconfig.json`: `"strict": true`, `"module": "Node16"`, `"target": "ES2022"`,
`"outDir": "dist"`, `"rootDir": "src"`. Node 20 or later. Layout that scales:
`src/server.ts` (factory), `src/api.ts` (one upstream client), `src/tools/` (one
`registerXxxTools(server)` per domain), `src/stdio.ts` / `src/http.ts` (entry points).
Name the package `{service}-mcp-server`; for `npx` installs add a `bin` entry and
`#!/usr/bin/env node` on the first line of the stdio entry point.

## Server factory

```typescript
// src/server.ts
import { McpServer } from "@modelcontextprotocol/server";
import * as z from "zod/v4";

const API = process.env.TICKETS_API_URL;
if (!API) {
  console.error("TICKETS_API_URL is required, e.g. https://tickets.example.com/api");
  process.exit(1);
}

/** Its message is written for the model; every other error stays in the log. */
export class ToolFailure extends Error {}

async function callApi(path: string, signal: AbortSignal): Promise<unknown> {
  let res: Response;
  try {
    // stops when the client cancels, or after 20 seconds
    res = await fetch(`${API}${path}`, { signal: AbortSignal.any([signal, AbortSignal.timeout(20_000)]) });
  } catch (e) {
    if (e instanceof DOMException && e.name === "TimeoutError")
      throw new ToolFailure("The ticket API timed out. Retry once, or narrow the query.");
    throw e;
  }
  if (res.status === 404) throw new ToolFailure("Not found. Call tickets_search to list valid IDs.");
  if (res.status === 429) throw new ToolFailure("Rate limited. Wait 30 seconds before the next call.");
  if (!res.ok) throw new ToolFailure("The ticket API failed. Tell the user; do not retry.");
  return res.json();
}

/** Wrap every handler: the SDK sends the message of ANY thrown error to the model. */
export function guarded<A extends unknown[], R>(handler: (...args: A) => Promise<R>) {
  return async (...args: A) => {
    try {
      return await handler(...args);
    } catch (e) {
      if (!(e instanceof ToolFailure)) console.error(e);
      const text = e instanceof ToolFailure ? e.message : "Internal error. Tell the user; do not retry.";
      return { isError: true as const, content: [{ type: "text" as const, text }] };
    }
  };
}

const TicketPage = z.object({
  items: z.array(z.object({ id: z.string(), title: z.string(), status: z.string() })),
  has_more: z.boolean(),
  next_cursor: z.string().optional(),
});

/** Called per stdio connection and per HTTP request: always build a new instance. */
export function createServer(): McpServer {
  const server = new McpServer(
    { name: "tickets", version: "1.0.0" },
    { instructions: "Search before creating a ticket, to avoid duplicates." },
  );

  server.registerTool(
    "tickets_search",
    {
      title: "Search tickets",
      description:
        "Search tickets by free text. Use when the user asks to find, list or look up " +
        "tickets. Not for creating tickets (tickets_create). Newest first.",
      inputSchema: z.strictObject({
        query: z.string().min(2).describe("Words from the title or body"),
        status: z.enum(["open", "closed", "any"]).default("open"),
        limit: z.number().int().min(1).max(50).default(20),
        cursor: z.string().optional().describe("next_cursor of the previous page"),
      }),
      outputSchema: TicketPage,
      annotations: { readOnlyHint: true },
    },
    guarded(async ({ query, status, limit, cursor }, ctx) => {
      const params = new URLSearchParams({ q: query, status, limit: String(limit) });
      if (cursor) params.set("cursor", cursor);
      const page = TicketPage.parse(await callApi(`/tickets?${params}`, ctx.mcpReq.signal));
      return { structuredContent: page, content: [{ type: "text" as const, text: JSON.stringify(page) }] };
    }),
  );

  server.registerTool(
    "tickets_export",
    {
      description: "Export a project's tickets. Takes up to a minute; reports progress.",
      inputSchema: z.strictObject({ project: z.string() }),
    },
    guarded(async ({ project }, ctx) => {
      const progressToken = ctx.mcpReq._meta?.progressToken; // absent: the client did not ask
      for (let progress = 1; progress <= 3; progress++) {
        ctx.mcpReq.signal.throwIfAborted();
        if (progressToken !== undefined) {
          await ctx.mcpReq.notify({
            method: "notifications/progress",
            params: { progressToken, progress, total: 3 },
          });
        }
      }
      return { content: [{ type: "text" as const, text: `exported ${project}` }] };
    }),
  );

  return server;
}
```

## What the SDK does with a tool

- One zod object schema gives the advertised JSON Schema, validation before your
  handler, and the argument types. `.describe()` is the only documentation the model
  gets for an argument; JSDoc is not extracted.
- `z.strictObject` refuses unknown arguments, `z.object` drops them silently. Pass an
  object schema: raw shapes (`{ q: z.string() }`) are the v1 form.
- Arguments that fail come back as `isError` with the reason. No handler runs.
- With `outputSchema`, every *successful* result needs matching `structuredContent`,
  or the SDK replaces it with a validation error. Parse the upstream data with the same
  schema. `isError` results are exempt.
- Keep big results small by returning **fewer items** and a `next_cursor`, never by
  cutting text: a cut JSON string no longer matches `structuredContent`.

## Errors

| In a tool handler | What happens |
| --- | --- |
| `return { isError: true, content }` | the model reads your text |
| `throw new Error(msg)` | the model reads `msg`, whatever it contains |
| `throw new ProtocolError(...)` | same as any throw: still an `isError` result |

A raw `throw` therefore shows the model things like
`connect ECONNREFUSED 10.0.0.5:5432`. That is what `guarded` above is for. Resource and
prompt callbacks have no `isError`: throw `ProtocolError` or `ResourceNotFoundError`.

## Asking the user

Return the question; the client retries the call with the answer and the handler runs
again from the top:

```typescript
import { acceptedContent, inputRequired } from "@modelcontextprotocol/server";

const confirmSchema = z.object({ confirm: z.boolean() });

export function registerDelete(server: McpServer) {
  server.registerTool(
    "projects_delete",
    {
      description: "Delete a project after the user confirms.",
      inputSchema: z.strictObject({ project_id: z.string() }),
      annotations: { destructiveHint: true },
    },
    async ({ project_id }, ctx) => {
      const answer = acceptedContent(ctx.mcpReq.inputResponses, "confirm", confirmSchema);
      if (!answer) {
        return inputRequired({
          inputRequests: {
            confirm: inputRequired.elicit({
              message: `Delete project ${project_id}? This cannot be undone.`,
              requestedSchema: confirmSchema,
            }),
          },
        });
      }
      const text = answer.confirm ? `Deleted ${project_id}.` : "Not deleted: the user said no.";
      return { content: [{ type: "text", text }] };
    },
  );
}
```

- `acceptedContent` is `undefined` for a missing *and* a declined answer, so this
  version asks again after a refusal. Use `inputResponse(...)` to tell them apart.
- A client that declared no elicitation gets `-32021` before anything is asked.
- Several rounds need `requestState`. It passes through the client: mint and verify it
  with `createRequestStateCodec({ key, ttlSeconds })`, with one 32-byte key for all
  instances, and put no secret in it (it is signed, not encrypted).
- 2025 clients get the same question over the old push channel, from the same handler.

## Resources and prompts

```typescript
import { ResourceNotFoundError, ResourceTemplate } from "@modelcontextprotocol/server";

export function registerContext(server: McpServer) {
  server.registerResource(
    "ticket",
    new ResourceTemplate("tickets://{ticketId}", { list: undefined }), // readable, not listed
    { title: "Ticket", description: "One ticket by ID", mimeType: "application/json" },
    async (uri, { ticketId }) => {
      if (!String(ticketId).startsWith("T-")) throw new ResourceNotFoundError(uri.href);
      return { contents: [{ uri: uri.href, mimeType: "application/json", text: "{}" }] };
    },
  );

  server.registerPrompt(
    "investigate_incident",
    {
      title: "Investigate incident",
      description: "SOP: triage an incident end to end",
      argsSchema: z.object({ service: z.string() }),
    },
    ({ service }) => ({
      messages: [
        { role: "user", content: { type: "text", text: `Check ${service} alerts, deploys, error logs.` } },
      ],
    }),
  );
}
```

## Entry points: stdio and HTTP

```typescript
// src/stdio.ts
import { serveStdio } from "@modelcontextprotocol/server/stdio";
import { createServer } from "./server.js";

serveStdio(createServer);
console.error("tickets MCP server on stdio"); // stderr only: stdout is the protocol
```

```typescript
// src/http.ts
import { createMcpExpressApp } from "@modelcontextprotocol/express";
import { toNodeHandler } from "@modelcontextprotocol/node";
import { createMcpHandler } from "@modelcontextprotocol/server";
import { createServer } from "./server.js";

const node = toNodeHandler(createMcpHandler(createServer));
const app = createMcpExpressApp(); // express.json() + Host/Origin checks for localhost
// public: createMcpExpressApp({ host: "0.0.0.0", allowedHosts: ["mcp.example.com"] })
app.all("/mcp", (req, res) => void node(req, res, req.body));
app.listen(3000, "127.0.0.1", () => console.error("http://127.0.0.1:3000/mcp"));
```

- `createMcpHandler` keeps nothing between requests, so any instance can answer. It
  serves 2025 clients too, without sessions; `{ legacy: "reject" }` turns that off.
- It checks no `Host`, `Origin` or token. The Express, Hono and Fastify app helpers add
  the first two; on Workers, Deno or Bun (`export default handler`) put
  `hostHeaderValidationResponse` / `originValidationResponse` in front yourself.
- On a serverless host set `capabilities: { tools: { listChanged: false } }`, or
  clients hold a `subscriptions/listen` stream open until the platform kills it.
- Tracing is off by default: `new McpServer(info, { openTelemetry: true })`.
- Tokens and per-tool scopes: `mcp-server-auth`.

## Self-check

```typescript
// scripts/smoke.ts - run after every build: npx tsx scripts/smoke.ts
import { strict as assert } from "node:assert";
import { Client } from "@modelcontextprotocol/client";
import { getDefaultEnvironment, StdioClientTransport } from "@modelcontextprotocol/client/stdio";

const client = new Client(
  { name: "smoke", version: "1.0.0" },
  { versionNegotiation: { mode: "auto" } }, // without it the client uses the 2025 handshake
);
await client.connect(
  new StdioClientTransport({
    command: "node",
    args: ["dist/stdio.js"],
    env: { ...getDefaultEnvironment(), TICKETS_API_URL: process.env.TICKETS_API_URL ?? "" },
  }),
);
const { tools } = await client.listTools();
assert.deepEqual(tools.map((t) => t.name).sort(), ["tickets_export", "tickets_search"]);
const ok = await client.callTool({ name: "tickets_search", arguments: { query: "db" } });
assert.ok(!ok.isError, JSON.stringify(ok.content));
const bad = await client.callTool({ name: "tickets_search", arguments: { query: "x" } });
assert.equal(bad.isError, true, "a one-character query must be refused");
await client.close();
```

## From v1 to v2

`npx @modelcontextprotocol/codemod@2 v1-to-v2 .` at the package root does the
renames; then `grep -rn '@mcp-codemod-error' .` for what it could not. It leaves zod 3 in
`package.json`: raise it to `^4.2` yourself.

| v1 (`@modelcontextprotocol/sdk`) | v2 |
| --- | --- |
| `sdk/server/mcp.js`, `sdk/server/stdio.js` | `@modelcontextprotocol/server`, `.../server/stdio` |
| `inputSchema: { q: z.string() }`, zod 3 | `inputSchema: z.object({...})`, zod 4.2+ |
| `server.tool()`, `.resource()`, `.prompt()` | `registerTool`, `registerResource`, `registerPrompt` |
| `new StdioServerTransport()` + `connect` | `serveStdio(createServer)` |
| `StreamableHTTPServerTransport` per request | `createMcpHandler(createServer)` |
| `extra.signal`, `extra.authInfo` | `ctx.mcpReq.signal`, `ctx.http?.authInfo` |
| `McpError`, `ErrorCode` | `ProtocolError`, `ProtocolErrorCode` |

Staying on v1: `@modelcontextprotocol/sdk@^1.32`, whose fixes are promised for at
least six months after 2026-07-27. A running v1 server with sessions can move in
steps: route with `isLegacyRequest` in front of a v2 handler.

## Checklist

- [ ] `@modelcontextprotocol/server@^2.3` and `zod@^4.2`; nothing from `@modelcontextprotocol/sdk`
- [ ] the factory returns a new server every call; clients and pools live at module scope
- [ ] every handler wrapped so that no raw exception text reaches the model
- [ ] upstream calls take `ctx.mcpReq.signal` and a timeout
- [ ] descriptions say when to use and when not; every argument has `.describe()`
- [ ] nothing writes to stdout (`scripts/check_stdio_hygiene.py`)
- [ ] HTTP mounted behind Host/Origin checks, `allowedHosts` set when public
- [ ] `tsc` strict passes and the self-check passes
