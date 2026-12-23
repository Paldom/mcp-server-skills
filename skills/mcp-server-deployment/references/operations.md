# MCP server operations — reference configurations

Verified 2026-12-23; registry facts from <https://modelcontextprotocol.io/registry/quickstart>
(preview — re-verify before publishing).

**Contents:** [Reference architecture](#reference-architecture) ·
[Probes & rollout](#probes--rollout) · [Observability](#observability) ·
[MCPB manifest anatomy](#mcpb-manifest-anatomy) ·
[server.json anatomy](#serverjson-anatomy) · [Publishing from CI](#publishing-from-ci) ·
[Gateway pattern](#gateway-pattern) ·
[Compatibility matrix template](#compatibility-matrix-template)

## Reference architecture

```
Agent/Host → Ingress (TLS, WAF) → Auth layer (OAuth RS validation)
          → MCP service, N stateless nodes
               ├── Postgres   durable state, audit pointers
               ├── Redis      handles (user-bound keys), rate limits, change-event bus
               ├── Queue → workers   slow/fan-out tools
               └── OTel collector → traces/metrics/logs
```

Modular monolith until org/scale boundaries force a split. The MCP-facing
service stays thin: protocol handling, authz, validation, quotas,
orchestration; heavy work goes behind the queue so tool p95 stays flat.

State key discipline: `basket:{user_id}:{handle}` with the user taken from the verified
token — bound to identity, TTL'd, survives node death. Shared across replicas besides
that: the `requestState` key, and the bus if you serve `subscriptions/listen`.

## Probes & rollout

```yaml
livenessProbe:  { httpGet: { path: /health/live,  port: 8080 }, periodSeconds: 10 }
readinessProbe: { httpGet: { path: /health/ready, port: 8080 }, periodSeconds: 5 }
startupProbe:   { httpGet: { path: /health/start, port: 8080 }, failureThreshold: 30, periodSeconds: 5 }
```

`/health/ready` returns 200 only when DB/cache/critical downstreams answer and
auth discovery would succeed. The SDKs ship no health route: add your own next to `/mcp`
(Python: `@mcp.custom_route`, which is never authenticated). Canary (Argo Rollouts shape):

```yaml
strategy:
  canary:
    steps:
      - setWeight: 10
      - pause: { duration: 5m }    # verify: discover, auth metadata, canonical tools/call
      - setWeight: 50
      - pause: { duration: 10m }
```

Verification at each pause is a scripted client run, not a dashboard glance. The
Inspector CLI is enough, because its exit codes separate the failures (`3` auth, `4`
unreachable, `5` the tool failed):

```bash
npx @modelcontextprotocol/inspector@2 --cli --config canary.json --server canary --stored-auth-only \
  --method tools/call --tool-name orders_search --tool-arg email=canary@example.com --format json
```

`canary.json` (mode 600, written from the CI secret store, never committed) keeps the token
off the command line:

```json
{ "mcpServers": { "canary": { "type": "streamable-http", "url": "https://canary.example.com/mcp",
  "headers": { "Authorization": "Bearer <token>" }, "protocolEra": "modern" } } }
```

## Observability

Names come from the OpenTelemetry MCP conventions
(<https://github.com/open-telemetry/semantic-conventions-genai/tree/main/docs/mcp>, still
in development, so pin your SDK and expect renames):

- One SERVER span per request, `tools/call orders_search`, with `mcp.method.name`,
  `mcp.protocol.version`, `gen_ai.operation.name=execute_tool`, `gen_ai.tool.name`, and
  `error.type` when it failed. Downstream calls nest under it; add `user.id` yourself.
- Both SDKs only create the data. Install the OpenTelemetry SDK and an OTLP exporter, or
  nothing leaves the process.
- Tool arguments and results are opt-in attributes. Leave them off, or redact first.

| Metric | Type | Alert when |
| --- | --- | --- |
| `mcp.server.operation.duration` by `mcp.method.name`, `gen_ai.tool.name`, `error.type` | histogram, s | error share sustained ↑, p95 over SLO |
| open `subscriptions/listen` streams (own gauge) | gauge | saturation |
| `initialize` requests (same histogram, by method) | share | shows how many 2025 clients are left |
| auth-discovery failures, readiness (own) | counter, gauge | > 0 sustained, drops |
| cost units by tool (own) | counter | per-caller anomaly in logs (security signal) |

## MCPB manifest anatomy

`.mcpb` = zip(server files + `manifest.json`). This manifest passes `mcpb validate` 2.1.2:

```json
{
  "manifest_version": "0.3",
  "name": "acme-tickets",
  "version": "1.2.0",
  "description": "Search and manage Acme tickets",
  "author": { "name": "Acme" },
  "server": {
    "type": "node",
    "entry_point": "dist/index.js",
    "mcp_config": {
      "command": "node",
      "args": ["${__dirname}/dist/index.js"],
      "env": { "ACME_API_KEY": "${user_config.api_key}" }
    }
  },
  "user_config": {
    "api_key": {
      "type": "string",
      "title": "API key",
      "description": "Create one under Settings > API keys",
      "sensitive": true,
      "required": true
    }
  }
}
```

- `"sensitive": true` masks the input and stores it in the OS keychain. Hand it over
  through `env`, never through `args`, where every local process can read it.
- `mcpb init` asks questions interactively; write the file by hand in an agent session.
- Node: bundle production `node_modules` (`npm ci --omit=dev`). Python: server type `uv`
  with a `pyproject.toml` (manifest 0.4); classic `python` bundles break on compiled
  dependencies. `mcpb sign` signs the result.
- Keep tool calls self-contained (connect per call) so a misconfigured install still
  starts and lists tools.

## server.json anatomy

```json
{
  "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
  "name": "io.github.acme/tickets",
  "description": "Search and manage Acme tickets from any MCP client.",
  "repository": { "url": "https://github.com/acme/tickets-mcp", "source": "github" },
  "version": "1.2.0",
  "packages": [
    { "registryType": "npm", "identifier": "@acme/tickets-mcp", "version": "1.2.0",
      "transport": { "type": "stdio" },
      "environmentVariables": [
        { "name": "ACME_API_KEY", "description": "API key", "isRequired": true, "isSecret": true } ] }
  ],
  "remotes": [ { "type": "streamable-http", "url": "https://mcp.acme.com/mcp" } ]
}
```

| `registryType` | `identifier` | `version` | Ownership marker |
| --- | --- | --- | --- |
| `npm` | package name | exact version | `"mcpName": "<server name>"` in package.json |
| `pypi`, `nuget` | package name | exact version | `mcp-name: <server name>` in the README, an HTML comment is fine |
| `cargo` | crate name | exact version | the same line, but visible: crates.io strips comments |
| `oci` | `ghcr.io/acme/tickets:1.2.0` | leave out | `LABEL io.modelcontextprotocol.server.name="<server name>"` |
| `mcpb` | GitHub/GitLab release asset URL | optional | none; `fileSha256` is required and clients check it |

- `description`: at most 100 characters. `name`: the GitHub owner exactly as GitHub writes
  it, capitals included. `version`: unique per publish; ranges and `latest` are refused.
- Remote-only server: `remotes` without `packages`. The registry proves you own the name,
  not the URL; a domain namespace (`com.acme/...`) shows users both belong together.
- A tenant in the URL: `https://{tenant}.acme.com/mcp` plus a `variables` entry.
- The schema URL carries a date — check for a newer one before publishing.

## Publishing from CI

GitHub Actions with OIDC needs no stored registry secret and is the way to publish under an
organization: `permissions: { id-token: write, contents: read }`, publish the package, then
`mcp-publisher login github-oidc` and `mcp-publisher publish`. Pin the `mcp-publisher`
release and verify its Sigstore bundle with `cosign` rather than piping `releases/latest`
into `tar`; the full workflow is at
<https://modelcontextprotocol.io/registry/github-actions>.

## Gateway pattern

Running several servers for one org? An MCP gateway (reverse proxy +
catalog) gives a single entry point with central auth termination, rate
limits, audit, kill switches, and transport translation. The servers behind
it still validate what reaches them (defense in depth). Commercial and OSS
gateways exist; evaluate against: OAuth RS conformance, per-tool policy,
audit export, and description-drift detection.

## Compatibility matrix template

| Server version | Protocol revisions | SDKs | Clients tested |
| --- | --- | --- | --- |
| 2.0.x | 2026-07-28, 2025-11-25, 2025-06-18 | mcp 2.4 / TS server 2.6 | Claude Code, Claude Desktop, VS Code |
| 1.2.x | 2025-11-25, 2025-06-18 | mcp 1.30 / TS sdk 1.32 | Claude Desktop |

Keep it in the README and update it on every release. List a client only after you ran it.
