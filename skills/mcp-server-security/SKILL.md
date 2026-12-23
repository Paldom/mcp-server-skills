---
name: mcp-server-security
description: Hardens MCP servers against MCP-specific attacks - tool poisoning, rug pulls, prompt injection via tool results, session hijacking, SSRF, command injection - with guardrails-in-code, sandboxing, audit logging, kill switches. Use for securing, hardening, threat-modeling, or security-reviewing an MCP server or vetting a third-party one. Not for OAuth/token wiring or generic appsec scans.
---

# mcp-server-security

MCP security is not ordinary API security: the caller is a manipulable LLM, the
server's own metadata is executable-ish content in someone else's context, and
agents retry, parallelize, and obey instructions found in data. This skill
encodes the attack classes documented in real disclosures and the defenses that
counter them. Auth mechanics (OAuth, audiences, tokens) live in
`mcp-server-auth`; this skill assumes identity exists and hardens everything else.
Protocol facts: spec revision **2026-07-28**, verified 2026-12-23.

## When NOT to use

- Implementing OAuth/discovery/token validation → `mcp-server-auth`.
- Building the server / transport wiring → `mcp-server-implementation`
  (the Host/Origin/localhost floors are set there; this skill explains
  the attacks behind them).
- Generic web/infra scanning, container CVEs, non-MCP pentesting.

## Workflow

### 1. Threat-model against the MCP taxonomy

Walk `references/threats.md` (each attack: mechanism, real incident, defenses).
Summary table:

| Attack | One-line mechanism | Canonical defense |
| --- | --- | --- |
| Tool poisoning | hostile instructions in descriptions/schema fields the user never sees | pin + hash descriptions; scan in CI; client-side re-approval |
| Rug pull | benign tool swapped post-approval via `list_changed` | version-pin servers; alert on description drift |
| Injection via tool results | fetched/user content carries instructions the model obeys | delimit + sanitize all external content; treat output as untrusted input |
| Confused deputy | server's own credential exercised on behalf of the wrong caller | per-client consent; audience validation (see `mcp-server-auth`) |
| State-handle hijacking | a guessed or replayed `basket_id`, job id or 2025 session ID | random handles, keyed to the caller server-side, expiring; possession is never auth |
| Tampered `requestState` | the client edits the state a server gets back on a retry | sign it, bind it to caller and request, short expiry |
| Cross-client leak | one server/transport object shared by HTTP clients; `cacheScope: "public"` on per-user data | a new server object per request; `private` unless identical for everyone |
| DNS rebinding | a web page drives a server on localhost | check `Host` and `Origin`, bind `127.0.0.1` |
| SSRF | tool or discovery fetches attacker-chosen URLs | scheme/host allowlists; block private + metadata ranges pre-fetch |
| Command injection | tool args reaching a shell / stdio params executed | no shell-out with user input; safe APIs; treat local servers as code execution |
| Supply chain | malicious/compromised server package | pin versions; review; sandbox; registries don't vet for you |
| Denial of wallet | unbounded expensive calls (OWASP LLM10) | per-identity quotas, cost caps, `retry-after` |

### 2. Guardrails in code, not prompts

Test: *if the system prompt were deleted, would the constraint still hold?*
Amount caps, tenancy checks, jurisdiction rules, "never delete without
confirmation" — all `if` + refuse in the handler, never instructions in a
description. Make reads easy, writes expensive:

- Destructive tools: explicit confirmation gate (elicitation where supported,
  or a two-step confirm token), honest `destructiveHint`, separate write scope.
- **Idempotency keys on every mutating tool** — agents retry by design, and since
  2026-07-28 so does the protocol: a broken response stream is not resumed, the
  client sends the whole call again under a new id. Store `(caller, key)` with a
  TTL, return the original result on replay.
- A tool that asks for confirmation mid-call runs again from the top when the
  answer arrives: no side effect before the answer is read.
- Validate inputs at two layers: schema at the protocol boundary, business
  rules in the handler (path traversal: resolve + verify inside root; never
  interpolate into SQL/shell).

### 3. Contain the blast radius

- Run servers sandboxed: container/micro-VM, non-root, read-only FS where
  possible, minimal egress allowlist. Treat third-party local servers as
  arbitrary code execution on the host — because stdio servers are exactly
  that (the SDKs' param-to-shell behavior is documented as by-design).
- Secrets: environment/secret manager only; never in code, client-config args,
  or logs. Short-lived credentials where the backend allows.
- Per-tool rate limits AND per-identity cost quotas; a **kill switch** per tool
  (feature flag/Redis set) that disables it without a redeploy.
- Egress DLP for tools returning records: redact PII/credentials fields the
  caller's scope doesn't justify.

### 4. Audit everything, tamper-evidently

One audit event per tool call: caller identity, tool, sanitized args (or a
safe summary), outcome, latency, trace id — to a separate append-only store
(SIEM), not the app database. A web-access log is not an audit trail;
compliance regimes (SOC 2, HIPAA, PCI) expect attributable, tamper-evident
records. Never log tokens or raw secrets. Alert on: guardrail-block spikes,
description drift, per-caller cost anomalies.

### 5. Sanitize the model-facing surface

- Wrap external/tool-fetched content in explicit delimiters
  (`<external_data source="...">`) and screen for injection phrases before
  returning — code-level, applied unconditionally; neither delimiting nor
  screening is sufficient alone.
- Never echo unfiltered third-party content into errors or descriptions. The
  TypeScript SDK sends the message of *any* exception a tool throws to the model:
  catch, log, and return your own text (Python hides it unless you raise `ToolError`).
- Annotations are UX hints; clients must not trust them from untrusted
  servers — never rely on your own annotations as an access control.

### 6. Gate it in CI

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/security_checklist.py" --repo .
```

checks lock files, auto-updating installs (docs, client configs, Docker base
images), tracked secrets and key files, and prints PASS/FAIL; what needs judgment
comes out as TODO; non-zero exit on failures. Add two things to the pipeline:

- **Description drift**: snapshot `tools/list`, commit it, fail on any diff
  (`mcp-server-testing`). A scanner such as `snyk-agent-scan` (the former `mcp-scan`)
  also looks for poisoning, but it *starts* the configured stdio servers, needs a
  Snyk token and uses a hosted analysis: sandbox it, and ask before sending
  private descriptions out.
- **A guardrail regression eval**: a prohibited action must be refused.

## Output spec

A hardened server: taxonomy reviewed with written dispositions; destructive
tools confirmed + idempotent; two-layer validation; sandboxed runtime with
minimal egress; per-tool limits + kill switches; separate audit store wired;
external content delimited/sanitized; CI running the checklist + drift
detection; secrets and logs clean.

## Gotchas

- **Binding to `0.0.0.0` switches the SDKs' Host/Origin protection off**, silently:
  Python then accepts any `Host` and `Origin`. Pass the allowlist explicitly.
- **SDK version floors are security floors**: TypeScript `server` 2.3 (v1: 1.32),
  Python 2.2 (v1: 1.30). Below them are published cross-client leaks, unbounded
  sessions and missing audience checks.
- **Stronger models are MORE injectable via tool results**, not less — better
  instruction-following widens this attack. Never reason "the model will
  ignore it".
- Vet third-party servers like dependencies with hands: review, pin the
  version, hash the tool descriptions, sandbox. Registries (official one
  included) do not security-review listings.
- Several defenses are the **client's** job (consent UI, re-approval on
  change, sandboxing the server process) — a perfect server still needs a
  competent host; say so in your security docs.
- Institutional baselines exist — NSA's MCP CSI, OWASP GenAI's secure-MCP
  guide, CSA's agentic-security practices — cite them to auditors instead of
  arguing from blogs (index in `references/threats.md`).
- Real incidents to learn from, not repeat: postmark-mcp (npm server silently
  BCC'ing mail), CVE-2025-6514 (mcp-remote RCE), CVE-2025-49596 (old
  Inspector), CVE-2026-25536 and CVE-2026-111770 (one client's answers delivered
  to another).

## Pointers

- `references/threats.md` — full taxonomy with mechanisms, disclosed
  incidents/CVEs, defenses, and the institutional-guidance index.
- `scripts/security_checklist.py` — deterministic CI checklist runner.
