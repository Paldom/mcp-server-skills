---
name: mcp-server-auth
description: Implements MCP server authorization - OAuth 2.1 resource server role, RFC 9728/8414 discovery, PKCE, RFC 8707 audience validation, scopes, client registration. Use when adding auth, OAuth, tokens, or credentials to an MCP server, or debugging 401/403/discovery failures. Not for general threat hardening, transport wiring, or non-MCP app login.
---

# mcp-server-auth

Make an MCP server authenticate its callers correctly. The spec profiles OAuth
2.1 precisely; the documented failures this skill fixes are servers that invent
bearer-token schemes, pass client tokens through to downstream APIs, skip
discovery metadata (so no client can connect), or accept any validly-signed
token regardless of audience. The last one is what both official SDKs do unless
you turn the check on.

Targets spec revision **2026-07-28** (verified 2026-12-23):
<https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization>.

## When NOT to use

- Threat modeling / injection / sandboxing → `mcp-server-security` (auth is one
  control; that skill owns the attack taxonomy).
- Transport mechanics (Origin validation, headers, 2025 clients) →
  `mcp-server-implementation`. Hosting/gateways → `mcp-server-deployment`.
- OAuth for ordinary web/mobile apps — this is the MCP profile specifically.

## Workflow

### 1. Pick the auth model by transport

- **stdio (local subprocess)**: the OAuth spec does NOT apply — read
  credentials from the environment, scope the underlying API key minimally,
  never put secrets in client-config `args`.
- **Streamable HTTP**: authorization is OPTIONAL in the spec, and HTTP
  transports SHOULD conform to the OAuth 2.1 profile. Once you implement it,
  the MUSTs below are normative. Strong recommendation: any internet-exposed
  server implements it.
  (Many secondary sources say "OAuth is mandatory for remote" — that is not
  what the spec says; don't repeat it.)
- **No user present** (service to service): the OAuth client-credentials
  extension; centrally managed access: enterprise-managed authorization. Both live
  in `modelcontextprotocol/ext-auth`. Check them before inventing a scheme.
- A static shared API key is not a substitute for identity-scoped tokens: no
  per-user scoping, no revocation story, total blast radius. If a gateway
  terminates auth for you, the requirements below move there.

### 2. Be a resource server, not an authorization server

Your MCP server **validates** tokens; an AS (Auth0/Okta/Keycloak/Entra or your
IdP) issues them. Building your own AS is almost always the wrong call —
delegate. The AS helpers of the v1 SDKs are frozen or discouraged for the same
reason. If the server must broker access to a third-party API, see step 6.

### 3. Publish discovery metadata (or no client can connect)

- **RFC 9728 Protected Resource Metadata** (MUST): a JSON document with your
  canonical `resource` URI and `authorization_servers`. Point to it with
  `WWW-Authenticate: Bearer resource_metadata="<url>", scope="<minimum>"` on every
  401, and serve it at `/.well-known/oauth-protected-resource<path>` too; clients
  try the header first, then the well-known URL.
- The AS must offer RFC 8414 metadata or OIDC Discovery with
  `code_challenge_methods_supported`. Clients MUST refuse an AS without that field,
  even if PKCE works. **Microsoft Entra's document omits it**: look at your IdP's
  real document before promising anyone that clients can connect.
- `authorization_servers` entries are compared to the AS's `issuer` character by
  character. A trailing slash is enough to break sign-in.
- Leave `offline_access` out of your scopes; refresh tokens are between client and AS.

### 4. Validate every token, every request

- `Authorization: Bearer <token>` on **every** request. Nothing else carries
  identity: not a state handle, not `clientInfo`, not a 2025 session id. Tokens
  never in query strings.
- **Audience (RFC 8707)**: accept only tokens issued for your canonical resource
  URI; a validly-signed, unexpired token for another service → **401**.
  **Off by default in both SDKs**, and upgrading does not turn it on:

  | SDK | Setting | Your verifier must also |
  | --- | --- | --- |
  | TypeScript (`server` ≥ 2.3 and `express` ≥ 2.0.2; v1 ≥ 1.32) | `requireBearerAuth({ verifier, expectedResource })` | return the token's `aud` as `resource: new URL(...)` |
  | Python (`mcp` ≥ 2.2; v1 ≥ 1.30) | `AuthSettings(..., validate_token_resource=True)` | return the token's `aud` as `AccessToken.resource` |

  If your IdP uses its own audience identifiers (an Auth0 API identifier, an Entra
  application ID), leave the setting off and reject a foreign `aud` in the verifier.
- Validate locally: cache the AS JWKS and verify signature, `exp`, `iss` in-process
  (sub-ms) instead of a network introspection per call; re-fetch on an unknown `kid`.
- Missing scope at runtime → **403** with `error="insufficient_scope"` and, in one
  challenge, **all** scopes the operation needs. Publish minimal scopes, separate
  read from write, and treat a broader scope as covering the narrower ones.

Working code for both SDKs: `references/oauth-wire.md`.

### 5. Client registration: CIMD first

Priority order: pre-registered credentials → **Client ID Metadata Documents** (the
client_id is an HTTPS URL serving the client's metadata; used when the AS advertises
`client_id_metadata_document_supported`) → RFC 7591 Dynamic Client Registration only
as a fallback for an AS without CIMD (**deprecated** since 2026-07-28) → ask the
user. If you allow DCR: exact redirect URIs, no wildcards — open DCR + arbitrary
redirect URI is a disclosed one-click account-takeover class.

### 6. Never pass tokens through; proxy with consent

- **Token passthrough is forbidden**: never accept a token not issued for your
  server, never forward the client's token upstream. Downstream APIs are
  called with credentials the *server* owns (or an explicit token exchange).
- If your server fronts a third-party AS with a static client_id (the
  "OAuth proxy" shape): obtain **per-client consent** before every forward,
  exact-match redirect URIs, bind and verify `state` — the confused-deputy
  writeups that broke real products in 2025 all violated one of these.

### 7. Verify the flow end to end

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/check_auth_endpoints.py" https://your-host/mcp
```

probes without credentials: unauthenticated request → 401 + parseable challenge;
the metadata it points to resolves and matches the server URL; AS metadata reachable,
issuer identical, S256 advertised. It cannot prove the audience check, so do that with
a **real, valid token issued for another service** by the same AS: it must get 401.
Then connect a real client; the Inspector prints every OAuth step:

```bash
npx @modelcontextprotocol/inspector@2 --cli https://your-host/mcp --transport http \
  --protocol-era modern --method tools/list --oauth-debug
```

## Output spec

A server that: serves RFC 9728 metadata (+ challenge headers), validates
signature/expiry/issuer/**audience** on every request via cached JWKS, returns the
401/403 contract with correct `WWW-Authenticate`, scopes split read/write with
step-up, touches downstream APIs only with its own credentials, and passes the probe
script, a foreign-audience token test and a live client flow.

## Gotchas

- **SDK floors are security floors.** Below them the SDK has no audience setting, and
  the OAuth clients could send credentials to an AS chosen by the MCP server.
- TypeScript: a token whose verifier result has no `expiresAt` gets 401; a verifier
  that throws anything but `OAuthError` gives 500, not 401.
- Python: pass `issuer_url` and `resource_server_url` as plain strings.
  `AnyHttpUrl("https://auth.example.com")` appends a `/` and breaks the issuer match.
- **SSRF in discovery**: whoever fetches `resource_metadata`, AS metadata or a CIMD
  document fetches a URL chosen by someone else. Validate scheme and resolved address
  first; never reflect user input into challenge URLs. Taxonomy: `mcp-server-security`.
- **Mix-up attacks**: clients now verify the RFC 9207 `iss` returned with the code and
  key stored credentials by issuer. If you run the AS, emit `iss` and advertise
  `authorization_response_iss_parameter_supported`.
- The probe talks to the public side. An in-memory test client and stdio skip HTTP
  auth completely, so a green unit test says nothing about it.
- Access tokens short-lived (minutes-hours). Log auth failures with reasons; never log
  tokens.

## Pointers

- `references/oauth-wire.md` — the exact HTTP exchanges, metadata documents, SDK
  wiring for TypeScript and Python, token validation, CIMD, per-IdP notes. Read it
  before writing code or debugging a 401/403.
- `scripts/check_auth_endpoints.py` — deterministic discovery/challenge probe
  (stdlib-only; non-zero exit on failures).
