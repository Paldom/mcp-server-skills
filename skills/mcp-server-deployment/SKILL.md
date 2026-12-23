---
name: mcp-server-deployment
description: Deploys, operates, and distributes MCP servers - stateless scaling, session externalization, observability, health probes, canary rollouts, MCPB bundles, npm/PyPI packaging, MCP Registry publishing, versioning. Use when the user asks to deploy, host, scale, operate, package, publish, or version an MCP server. Not for writing server code, auth flows, hardening, or evals.
---

# mcp-server-deployment

Run and distribute an MCP server for real users. The failures this skill
fixes: a server that answers `421` or `403` to everyone the moment it gets a real
hostname, state in process memory that breaks behind a load balancer, servers
with no observability into per-tool behavior, big-bang deploys of a protocol
surface agents depend on, and "distribution" that ends at a git clone.

Verified 2026-12-23: spec revision 2026-07-28, server.json schema 2025-12-11, MCPB
manifest 0.3. The registry is still in **preview** — re-check
<https://modelcontextprotocol.io/registry/quickstart> before publishing.

## When NOT to use

- Writing/fixing server code or transports → `mcp-server-implementation`
  (incl. SSE→Streamable HTTP migration).
- OAuth/token wiring → `mcp-server-auth`. Hardening/sandboxing →
  `mcp-server-security`. Evals/load-test design → `mcp-server-testing`.
- Generic web-app deployment with no MCP server involved.

## Workflow

### 1. Choose the delivery modes

| Audience | Ship as |
| --- | --- |
| Technical users, local | npm/PyPI package run over stdio (pinned install command; never `npx -y pkg@latest` in docs) |
| Non-technical users, local | **MCPB bundle** (`.mcpb`): zip + manifest, one-click install; mark secrets `"sensitive": true` → OS keychain |
| Multi-user / SaaS | hosted Streamable HTTP service |
| Both local + remote | one core tool layer, thin per-transport entrypoints |

### 2. Architect the remote service stateless

- The protocol has no sessions: every request stands alone, so any node answers any
  request behind a plain load balancer. Keep it that way: job, basket and workflow
  state live in Redis/Postgres under explicit handles bound to the user.
- **What still ties nodes together**, and is forgotten until the second replica:
  - a shared `requestState` key (and, in Python, the same server name) if any tool asks
    the user something mid-call; the default key is random per process, so retries fail
    at random with `Invalid or expired requestState`;
  - a shared bus for `subscriptions/listen` if you announce changes; otherwise turn
    `listChanged` off;
  - clients on 2025 revisions: Python keeps *their* sessions in memory unless
    `stateless_http=True`; TypeScript's `createMcpHandler` serves them without sessions.
- **Set the Host/Origin allowlist before the first deploy.** Python answers every
  request to a real hostname with `421` until `transport_security` names it. Binding to
  `0.0.0.0` instead "fixes" that by switching the protection off.
- Modular monolith first; queue/workers behind slow or fan-out tools to keep
  p95 tool latency flat; microservices only for concrete org/scale boundaries.
- Serverless: request ceilings kill long tool calls and long-lived streams. Return a job
  handle, and switch `listChanged` off so clients do not hold a stream open.
- Managed MCP platforms and gateways (auth/rate-limit/audit termination) are legitimate
  shortcuts — the auth requirements move there, they don't disappear. Gateways can route
  and limit on `Mcp-Method` / `Mcp-Name` without parsing bodies; the server verifies that
  the headers match the body.

### 3. Health and rollout

- Liveness = process wedged; **readiness = real dependency health** (DB,
  cache, downstream APIs, auth discovery) — not "port open".
- Progressive delivery: canary or blue/green; at each step run a scripted client:
  `server/discover`, the auth metadata, one canonical `tools/call`, and an `initialize`
  as long as you serve 2025 clients. Then shift more traffic. Every call is one
  independent request, which makes canaries cheap — use them.
- Containers: slim base, non-root, pinned image tags, resource limits.

### 4. Observability per tool call

- **Use the OpenTelemetry MCP conventions; do not invent names.** Span
  `tools/call <tool>`, attributes `mcp.method.name`, `gen_ai.tool.name`, `error.type`;
  histogram `mcp.server.operation.duration`. The Python SDK emits the spans by default,
  TypeScript with `{ openTelemetry: true }`; both need an exporter. Trace context
  travels in `_meta` (`traceparent`).
- `isError` results are HTTP 200, so load-balancer metrics never see them: alert on the
  per-tool error rate from the spans.
- One structured log line per call with the same trace id. Identity goes in span
  attributes and log fields — never in metric labels (cardinality).
- Alert on: sustained 5xx, 421/403 after a deploy, auth-discovery failures, tool timeout
  spikes, readiness drops, per-caller cost anomalies. Guardrail blocks are the security
  signal — `mcp-server-security` consumes these.
- Logs redact secrets/PII (audit-store rules live in `mcp-server-security`).

### 5. Package for local install

MCPB: `manifest.json` + server files zipped. Node is the low-friction choice (Claude
Desktop ships a Node runtime); a classic Python bundle cannot portably carry compiled
dependencies, and the MCP SDK has one (pydantic), so use the `uv` server type.
Validate before packing: every `user_config` field needs a `description`, which most
examples forget.

```bash
npx @anthropic-ai/mcpb@2.1.2 validate manifest.json && npx @anthropic-ai/mcpb@2.1.2 pack . acme-tickets.mcpb
```

For npm/PyPI: ship an executable entrypoint (`npx your-server@1.2.3` /
`uvx your-server@1.2.3`), document the exact pinned client-config JSON, and keep
tool code per-call self-contained so a misconfigured install can still start
and list tools (users see the config error at call time, not a dead server).
Server docs ship with the package: every tool documented with at least a few
working invocation examples, required permissions/scopes, and rate limits.

### 6. Publish to the MCP Registry

```bash
brew install mcp-publisher            # or a pinned release binary; CI: see operations.md
mcp-publisher init                    # scaffolds server.json
python3 "${CLAUDE_SKILL_DIR}/scripts/check_server_json.py" server.json --package-json package.json
mcp-publisher validate                # online schema check, publishes nothing
mcp-publisher login github            # the io.github.<user>/* namespace
mcp-publisher publish                 # permanent: ask the user first
```

**Stop before `publish` and get the user's go-ahead.** A published version and its
metadata cannot be changed or erased, only hidden (`mcp-publisher status --status deleted`).

- The package goes out first; the registry then checks an ownership marker in it: npm
  `mcpName` in package.json, PyPI/NuGet/Cargo an `mcp-name: <server-name>` line in the
  README, Docker the label `io.modelcontextprotocol.server.name`. MCPB needs a
  `fileSha256` and a GitHub/GitLab release URL.
- Refused: a description over 100 characters, a name whose capitals differ from the
  GitHub owner, a version range, a `version` field on a Docker package.
  `mcp-publisher validate` misses the per-package rules; the bundled script has them.
- `login github` cannot publish under an **organization** namespace; use GitHub Actions
  (OIDC) or a token with `read:org`. Custom domains verify by DNS/HTTP challenge.
- The registry stores **metadata only**, feeds downstream catalogs, and does not
  security-review listings. Private servers do not belong there.

### 7. Version without breaking clients

- Server/package: **semver** — breaking tool-interface change = major.
- Protocol: date-based revisions, named on every request. Serve 2026-07-28 *and* the
  2025 handshake until your real clients have moved; clients that only speak the old one
  cannot upgrade themselves mid-connection. Watch the share of `initialize` requests to
  know when to stop. Deprecated features stay at least twelve months.
- Tool surface stability: additive fields over renames; deprecate with a
  notice window in tool descriptions (agents read them) before removal;
  schema-snapshot diff in CI (`mcp-server-testing`) catches accidents.
- Keep a README compatibility note: protocol revisions supported, clients
  tested, SDK version.

## Output spec

A production deployment: stateless nodes, external state under handles, shared
`requestState` key; Host/Origin allowlist set; readiness gated on real dependencies;
canary rollout verifying discover/auth/tool-call; per-tool spans+logs+metrics with
low-cardinality labels and actionable alerts; local packages (npm/PyPI and/or MCPB) with
pinned install docs; a validated `server.json`, published only after the user agreed;
semver + protocol compatibility note in the README.

## Gotchas

- A fresh deploy that refuses every client is the Host allowlist until proven otherwise.
  The client only shows a generic transport error; the reason is in the server log.
- Behind a TLS-terminating proxy, make the app trust `X-Forwarded-Proto` (uvicorn:
  `--proxy-headers --forwarded-allow-ips=<proxy>`), or it redirects clients to `http://`
  and they refuse.
- Client configs pinned to `@latest` re-introduce the supply-chain risk your
  pinning removed — pin in docs and MCPB manifests too.
- Registry preview status is real: data may be reset before GA; don't
  make the registry your only distribution channel.
- Proxies buffer or kill SSE. Send `X-Accel-Buffering: no`, test a progress-reporting
  tool through the real ingress, and prefer plain JSON responses where nothing streams.
  A cut stream is not resumed: the client repeats the whole call, so writes need
  idempotency keys.
- `cacheScope: "public"` lets any proxy hand a list to any user. Keep `private` unless the
  list is identical for everyone.
- A gateway that terminates auth/ratelimits does not exempt the server from
  validating what reaches it — defense in depth, not delegation.

## Pointers

- `references/operations.md` — reference architecture, probe/rollout/telemetry
  examples, MCPB manifest and server.json anatomy, publishing from CI, gateway pattern,
  compatibility matrix template. Read the section for the step you are on.
- `scripts/check_server_json.py` — deterministic registry-manifest gate, offline.
