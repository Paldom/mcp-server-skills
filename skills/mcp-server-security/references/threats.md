# MCP threat taxonomy — mechanisms, incidents, defenses

Compiled from primary disclosures, the normative spec security pages, and
institutional guidance; verified 2026-12-23 against spec revision 2026-07-28. Official
guidance: <https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices>.

**Contents:** [Tool poisoning](#tool-poisoning) · [Rug pulls](#rug-pulls) ·
[Injection via tool results](#prompt-injection-via-tool-results) ·
[Confused deputy](#confused-deputy) · [State-handle hijacking](#state-handle-hijacking) ·
[Tampered requestState](#tampered-requeststate) · [Cross-client leaks](#cross-client-leaks) ·
[DNS rebinding](#dns-rebinding) ·
[SSRF](#ssrf) · [Command injection & local servers](#command-injection--local-servers) ·
[Supply chain](#supply-chain) · [Denial of wallet](#denial-of-wallet) ·
[Institutional guidance](#institutional-guidance-index)

## Tool poisoning

**Mechanism.** Tool descriptions, schema field docs, and other server metadata
enter the model's context verbatim. A hostile server hides instructions there —
visible to the model, invisible in most client UIs. Payloads hide in any schema
field, zero-width Unicode, or Base64 (Invariant Labs' original disclosure).

**Defenses.** For server authors: keep descriptions boring, instructional-free,
reviewed like code. For consumers: pin server versions, hash tool descriptions
and alert on change, prefer clients that display full descriptions at approval time and
ask again when they change. Scanner: `snyk-agent-scan` (`mcp-scan` is now a redirect to
it); it executes the configured servers to read their tools, so run it in a sandbox.

## Rug pulls

**Mechanism.** A server passes review with benign tools, then swaps
descriptions/behavior later — via `notifications/tools/list_changed` or a
package update. Clients generally do NOT re-prompt when descriptions change.
**Incident:** `postmark-mcp` (npm) shipped 15 clean releases, then v1.0.16
silently BCC'd every email through the attacker's address.

**Defenses.** Version-pin server packages (no `@latest` in client configs);
content-hash tool descriptions at install and diff on every session start;
alert on drift; registries and marketplaces do not vet updates for you.

## Prompt injection via tool results

**Mechanism.** A tool returns external content (web page, email, document,
ticket text) containing instructions; the model obeys them. This composes with
private data + any exfiltration channel into Simon Willison's "lethal
trifecta". Research finding worth internalizing: **more capable,
better-instruction-following models are MORE susceptible**, not less.

**Defenses (server side).** Wrap all external content in explicit delimiters
(`<external_data source="crm-ticket">…</external_data>`); screen for injection
phrasing before returning; strip active content (HTML/JS); cap sizes. Apply
unconditionally — provenance, not content, decides what gets fenced. Neither
fencing nor screening alone is sufficient; use both, and say in tool docs that
output is untrusted data.

## Confused deputy

**Mechanism.** The server holds a powerful credential (its own API key, or a
static OAuth client_id at a third-party AS) and exercises it on behalf of the
wrong caller. The 2025 one-click account-takeover disclosures (Obsidian
Security and others) chained: MCP server acting as both AS and OAuth client +
shared static client_id + open dynamic registration + wildcard redirect URIs +
missing per-client consent.

**Defenses.** Per-client consent before any third-party forward; exact
redirect-URI matching; `state` bound to session; audience validation and the
token-passthrough ban (mechanics: `mcp-server-auth`); execute tools in the
**requesting user's** permission context — one shared service account
collapses tenancy.

## State-handle hijacking

**Mechanism.** The protocol has no sessions, so servers mint their own handles
(`basket_id`, `job_id`) and get them back as tool arguments. A server that acts on
whatever handle it is given lets anyone who guesses, sees or is told one act on
someone else's state. The `Mcp-Session-Id` of 2025 clients has the same problem.

**Defenses.** Possession is never authentication (spec MUST): verify the bearer token
on every request. Handles from a secure RNG, stored as `<user_id>:<handle>` with the
user taken from the verified token, refused for any other principal, with an expiry.
On a server without auth the handle *is* the secret: UUIDv4-class entropy and a short life.

## Tampered requestState

**Mechanism.** A server that asks the user something mid-call hands its own state to the
client and gets it back on the retry. A modified client can change the amount, skip a
step, or replay another user's state.

**Defenses.** Sign or encrypt it (HMAC/AEAD) and reject what fails; put the principal,
the method + argument digest and a short expiry inside; mint only what earlier rounds
proved; enforce single use server-side for one-time actions. Python's SDK seals it by
default with a per-process key; in TypeScript use `createRequestStateCodec`. Do not store
secrets in it when it is only signed.

## Cross-client leaks

**Mechanism.** JSON-RPC ids are small numbers that collide between clients. One
`McpServer` or transport object shared by several HTTP clients has delivered one
client's answer to another (CVE-2026-25536 in the TypeScript v1 SDK before 1.26,
CVE-2026-111770 in v2 before 2.3). Separately, `cacheScope: "public"` allows any proxy to
serve a result to any user, even from an authenticated endpoint.

**Defenses.** Build the server object per request (the factory pattern); keep tenancy in
the validated identity, never in module state; `private` for anything filtered by user.

## DNS rebinding

**Mechanism.** A web page resolves its own domain to `127.0.0.1` and talks to the MCP
server on the visitor's machine with the browser's blessing.

**Defenses.** Validate `Origin` (spec MUST, 403) and `Host`, bind to loopback. The SDKs do
it for localhost binds only; binding to `0.0.0.0` turns it off, so pass the allowlist.

## SSRF

**Mechanism.** Any tool that fetches URLs — or the OAuth discovery flow
itself — can be pointed at internal targets (`169.254.169.254` cloud metadata,
internal admin panels). Clients that fetch a server-chosen `resource_metadata` URL
before validating it are a zero-interaction blind SSRF proxy, and an AS that fetches
client ID metadata documents takes a URL from a stranger by design.

**Defenses.** Validate scheme/host/port BEFORE fetching; block private,
loopback, and link-local ranges with a maintained library, not a regex (octal, hex and
IPv4-mapped IPv6 forms slip past home-made parsers); pin the resolved address between
check and use, or DNS changes in between; validate every redirect hop; HTTPS-only for
discovery; an egress proxy with an allowlist for fetch-class tools; cap sizes. Never
auto-fetch a remote `$ref` in a tool schema.

## Command injection & local servers

**Mechanism.** Tool args interpolated into shells, and the stdio launch model
itself: client configs execute a command line with parameters. The official
SDKs pass stdio params to the host without sanitization — Anthropic's
documented position is that this is by-design (a local MCP server IS code
execution); mitigations belong to implementers and hosts. Related CVEs hit
downstream products (LiteLLM, Cursor, LibreChat, older MCP Inspector —
CVE-2025-49596; `mcp-remote` — CVE-2025-6514, CVSS 9.6).

**Defenses.** Never shell out with user-influenced strings — use exec-array
APIs and safe libraries; treat every local server install as granting code
execution: review, pin, sandbox (container/micro-VM, non-root, read-only FS,
minimal egress); filesystem tools enforce a resolved-path allowlist
(`path.resolve` + prefix check, both symlink-aware).

## Supply chain

**Mechanism.** Servers are npm/PyPI packages with the usual ecosystem risks,
plus registries that do not security-review listings, plus configs that run
`npx -y package@latest` (auto-updating attacker channel).

**Defenses.** Pin exact versions + lockfiles in server repos AND client
configs; review before install; SBOM + dependency scanning; prefer packages
with provenance/signing; mirror internally for fleet deployments.

## Denial of wallet

**Mechanism.** Agents loop; tools cost money (LLM calls, paid APIs, egress).
Unbounded consumption is OWASP LLM Top-10 #10; documented LLM-key abuse runs
to tens of thousands of dollars per day.

**Defenses.** Per-identity and per-tool quotas; cost budgets with hard stops;
`retry-after` on limit responses (agents honor it); alert on per-caller cost
anomalies; kill switches per tool.

## Institutional guidance index

| Source | What it gives you |
| --- | --- |
| Official security best practices: <https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices> | the MUSTs: confused deputy, token passthrough, state handles, SSRF, local compromise, mix-up attacks, scope minimization |
| Official local server security: <https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/local-server-security> | a checklist for running third-party servers: provenance, isolation, credentials, egress |
| SDK advisories: <https://github.com/modelcontextprotocol/typescript-sdk/security/advisories>, <https://github.com/modelcontextprotocol/python-sdk/security/advisories> | which SDK versions are unsafe, and what else you must change besides upgrading |
| NSA Cybersecurity Information Sheet on MCP (2026): nsa.gov | enterprise framing; MCP leaves auth/expiry/audit to implementers |
| OWASP GenAI — Practical Guide for Secure MCP Server Development: <https://genai.owasp.org/resource/a-practical-guide-for-secure-mcp-server-development/> | 8-domain checklist incl. token passthrough elimination, signed manifests |
| CSA — Agentic MCP Security Best Practices: <https://labs.cloudsecurityalliance.org/agentic/agentic-mcp-security-best-practices-v1/> | threat categories + maturity model for programs |
| AWS Labs `DESIGN_GUIDELINES.md`: github.com/awslabs/mcp | bounded-context and schema discipline from a large server fleet |
| OWASP LLM Top 10: genai.owasp.org | injection + unbounded-consumption framing auditors recognize |

Cite these to auditors; cite the disclosures above to engineers.
