# Wire contract: base protocol + Streamable HTTP (spec 2026-07-28)

Verified against the spec pages on 2026-12-23
(<https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http>,
`/basic/versioning`, `/basic/patterns/mrtr`, `/server/utilities/caching`). The v2 SDKs
implement this. Read it to debug a 4xx, to write a gateway, or when there is no SDK.

**Contents:** [One request](#one-request) · [Status and error codes](#status-and-error-codes) ·
[Results](#results) · [Input required](#input-required-mrtr) ·
[Subscriptions](#subscriptions) · [stdio](#stdio) · [Clients on 2025 revisions](#clients-on-2025-revisions) ·
[Moving off HTTP+SSE](#moving-off-httpsse)

## One request

There is no handshake and no session. Every request stands alone, as its own POST to
one endpoint:

```http
POST /mcp HTTP/1.1
Content-Type: application/json
Accept: application/json, text/event-stream
MCP-Protocol-Version: 2026-07-28
Mcp-Method: tools/call
Mcp-Name: tickets_search

{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{
  "name":"tickets_search","arguments":{"query":"db"},
  "_meta":{
    "io.modelcontextprotocol/protocolVersion":"2026-07-28",
    "io.modelcontextprotocol/clientCapabilities":{},
    "io.modelcontextprotocol/clientInfo":{"name":"curl","version":"0"}}}}
```

| Part | Rule |
| --- | --- |
| `_meta` | `protocolVersion` and `clientCapabilities` are required on every request; `clientInfo` is optional and unverified: never use it for a decision |
| `MCP-Protocol-Version` | must equal the `_meta` value |
| `Mcp-Method` | on every request |
| `Mcp-Name` | on `tools/call`, `prompts/get` (`params.name`) and `resources/read` (`params.uri`); non-ASCII travels as `=?base64?...?=` |
| Response | one JSON object, or an SSE stream for this request only: progress first, the result last. Send `X-Accel-Buffering: no` with SSE |
| Cancellation | the client closes the stream. Stop work; there is no resume (`Last-Event-ID` is gone) and the client re-issues the request |
| `Origin` | present and not allowed → 403. Local servers bind `127.0.0.1` |

A tool parameter can be mirrored into a header for routing: `"x-mcp-header": "Region"` in
its schema makes clients send `Mcp-Param-Region`. Only string/integer/boolean properties,
unique names, never a secret. One invalid annotation makes HTTP clients drop the whole tool.

## Status and error codes

| Situation | HTTP | JSON-RPC |
| --- | --- | --- |
| Header missing or different from the body | 400 | `-32020` HeaderMismatch |
| Client lacks a capability the call needs | 400 | `-32021`, `data.requiredCapabilities` |
| Version not supported | 400 | `-32022`, `data.supported` lists yours |
| Required `_meta` field missing | 400 | `-32602` |
| Unknown method | 404 | `-32601` |
| Unknown tool, bad cursor, resource not found | - | `-32602` (`-32002` is retired) |
| GET or DELETE on the endpoint | 405 | - |
| Bad `Origin` | 403 | - |

Do not invent codes between `-32020` and `-32099`; that range belongs to the spec.

## Results

- Every result has `resultType`: `"complete"`, `"input_required"`, or a value from an
  extension the client declared.
- `server/discover` is mandatory: `supportedVersions`, `capabilities`, optional
  `instructions` (a short usage manual the host may show the model; write one).
- `server/discover`, the four list methods and `resources/read` must carry `ttlMs` and
  `cacheScope`. SDK defaults are `0` and `private`. `public` means any proxy may serve it
  to any user, even behind auth: use it only for lists that are the same for everyone.
- A list may vary by the caller's authorization, never by connection.

## Input required (MRTR)

`tools/call`, `prompts/get` and `resources/read` may answer with
`resultType: "input_required"` and `inputRequests` (elicitation; sampling and roots are
deprecated) and/or an opaque `requestState`. The client sends the original request again,
with a new `id`, `inputResponses` and the unchanged `requestState`. Treat `requestState` as
attacker-controlled: sign it, bind it to the caller and the request, give it a short expiry,
and enforce single use server-side where it matters.

## Subscriptions

`subscriptions/listen` is a POST whose SSE response stays open and carries only the change
notifications the client asked for (`toolsListChanged`, `resourceSubscriptions`, ...). The
first message is `notifications/subscriptions/acknowledged`. Send a comment line (`:`) as a
keep-alive. The stream lives on one replica, so publishing from another needs a shared bus
(both SDKs have the hook, neither ships one across processes). Not needed? Do not advertise
`listChanged`.

## stdio

Newline-delimited JSON-RPC over stdin/stdout, UTF-8, no embedded newlines; the same `_meta`,
no headers. stdout carries only MCP messages, stderr anything. Cancellation is
`notifications/cancelled`. Exit when stdin closes. The process is not a conversation: one
connection can carry several, so keep no per-connection state. Credentials come from the
environment; the authorization spec does not apply.

## Clients on 2025 revisions

They open with `initialize` and send none of the new headers. A server that speaks only
2026-07-28 rejects them, and they cannot adapt, so keep serving both until your clients have
moved. The v2 SDKs do, on the same endpoint:

| | TypeScript `createMcpHandler` | Python `streamable_http_app` |
| --- | --- | --- |
| Default for 2025 clients | stateless, no `Mcp-Session-Id` | sessions in process memory |
| More than one worker | nothing to do | `stateless_http=True`, or sticky routing |
| Turn them away | `{ legacy: "reject" }` | no switch |

Where sessions exist: the ID is a random lookup key bound to the user, never
authentication; missing → 400, unknown → 404 and the client initializes again. Without
sessions, 2025 clients lose server-to-client requests and stream resumption.

## Moving off HTTP+SSE

The two-endpoint transport of 2024-11-05 has been deprecated since 2025-03-26 and may be
removed from a future revision.

1. Serve the single `/mcp` endpoint next to the old `/sse` + message endpoints, on its own
   path. Clients try a POST first and fall back to the old GET stream on 400, 404 or 405.
2. For a TypeScript server that cannot move at once, v2 ships the old transport frozen in
   `@modelcontextprotocol/server-legacy/sse`. Python: `mcp.run(transport="sse")` still works.
3. Watch the old endpoint's traffic, announce a date, delete it.
