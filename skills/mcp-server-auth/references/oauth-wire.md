# MCP authorization — wire contract and SDK wiring

Verified against spec revision 2026-07-28 on 2026-12-23
(<https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization> and its
sub-pages on discovery, client registration and security). SDK code was run against
`@modelcontextprotocol/server` 2.6 and `mcp` 2.4.

**Contents:** [RFC map](#rfc-map) · [The 401/403 contract](#the-401403-contract) ·
[Protected resource metadata](#protected-resource-metadata) ·
[AS metadata](#as-metadata) · [Token validation](#token-validation) ·
[Wiring: TypeScript](#wiring-typescript) · [Wiring: Python](#wiring-python) ·
[Client ID Metadata Documents](#client-id-metadata-documents) ·
[IdP notes](#idp-notes) · [Flow summary](#flow-summary)

## RFC map

| Standard | Role in MCP |
| --- | --- |
| OAuth 2.1 (draft-13) | base framework; PKCE required; implicit + password grants gone |
| RFC 9728 | Protected Resource Metadata — how clients find your AS (server MUST implement) |
| RFC 8414 / OIDC Discovery | AS metadata — clients MUST support both |
| RFC 8707 | Resource Indicators — audience-restricts tokens to your server (clients MUST send; you MUST enforce) |
| CIMD (draft-ietf-oauth-client-id-metadata-document) | recommended client registration (client_id = HTTPS URL) |
| RFC 9207 | `iss` in the authorization response; AS SHOULD send it, clients MUST check it |
| RFC 7591 | Dynamic Client Registration — deprecated since 2026-07-28, fallback only |

## The 401/403 contract

No/invalid/expired/wrong-audience token:

```http
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Bearer resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp",
  scope="orders:read"
```

Valid token, missing scope (step-up):

```http
HTTP/1.1 403 Forbidden
WWW-Authenticate: Bearer error="insufficient_scope", scope="orders:read orders:write",
  resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"
```

Challenge scopes are authoritative for the operation; the client adds the scopes it
already holds. Name everything the operation needs at once: one missing scope per
round means one login screen per scope.

## Protected resource metadata

`GET https://mcp.example.com/.well-known/oauth-protected-resource/mcp` (the endpoint's
path goes after the well-known part; the root form without a path also counts):

```json
{
  "resource": "https://mcp.example.com/mcp",
  "authorization_servers": ["https://auth.example.com"],
  "scopes_supported": ["orders:read"],
  "bearer_methods_supported": ["header"]
}
```

- `resource` is your **canonical URI**: what clients put in the RFC 8707 `resource`
  parameter, and what the audience has to be. Exact scheme, host, port and path, no
  trailing slash unless the URL needs one.
- `scopes_supported` is the *minimum* a client should ask for first; it requests all of
  them. Leave write scopes to the 403 challenge, and `offline_access` out.

## AS metadata

Clients try, in this order: for `https://auth.example.com/tenant1`,
`/.well-known/oauth-authorization-server/tenant1`, then
`/.well-known/openid-configuration/tenant1`, then
`/tenant1/.well-known/openid-configuration`; without a path, the first two. Fields that
decide whether MCP clients can connect:

```json
{
  "issuer": "https://auth.example.com/tenant1",
  "authorization_endpoint": "https://auth.example.com/tenant1/authorize",
  "token_endpoint": "https://auth.example.com/tenant1/token",
  "jwks_uri": "https://auth.example.com/tenant1/jwks.json",
  "code_challenge_methods_supported": ["S256"],
  "client_id_metadata_document_supported": true,
  "authorization_response_iss_parameter_supported": true
}
```

`issuer` must be identical to the entry in `authorization_servers`, and all AS endpoints
are HTTPS. Metadata whose endpoints mix a legitimate `authorization_endpoint` with someone
else's `token_endpoint` is a disclosed credential-theft vector.

## Token validation

Per request:

```
token  = bearer from the Authorization header          401 if absent/malformed
claims = verify signature, exp, iss (cached JWKS)      401 on failure; reject alg "none"
aud    contains my resource URI (or API identifier)    401  <- the MCP-specific check
scope  covers what this tool needs                     403 insufficient_scope
identity = claims.sub                                  drives tenancy, audit, rate limits
```

- `aud` may be a string, a list or absent. Absent means reject.
- JWKS cached with a sensible TTL + refresh on an unknown `kid`; no per-request network.
- Opaque tokens → RFC 7662 introspection (cache decisions briefly).
- Never accept a token "because it's from our IdP": the audience is what stops a token
  minted for another service.
- Derive the downstream tenant/DB handle from the validated identity per request; a single
  shared service account collapses your tenancy.

## Wiring: TypeScript

```typescript
import {
  createMcpExpressApp, getOAuthProtectedResourceMetadataUrl, mcpAuthMetadataRouter,
  requireBearerAuth, type OAuthTokenVerifier,
} from "@modelcontextprotocol/express"; // ^2.0.2: older versions ignore expectedResource
import { toNodeHandler } from "@modelcontextprotocol/node";
import { createMcpHandler, OAuthError, OAuthErrorCode, requireScopes } from "@modelcontextprotocol/server";

const resource = new URL("https://mcp.example.com/mcp");

const verifier: OAuthTokenVerifier = {
  async verifyAccessToken(token) {
    const claims = await verifyJwt(token); // yours: jose + remote JWKS, checks iss and exp
    if (!claims) throw new OAuthError(OAuthErrorCode.InvalidToken, "Unknown or expired token");
    const aud = [claims.aud ?? []].flat().find((a) => a === resource.href);
    return {
      token,
      clientId: claims.sub,
      scopes: (claims.scope ?? "").split(" ").filter(Boolean),
      expiresAt: claims.exp, // required: without it every token is refused
      resource: aud ? new URL(aud) : undefined,
    };
  },
};

const app = createMcpExpressApp({ host: "0.0.0.0", allowedHosts: [resource.hostname] });
app.use(mcpAuthMetadataRouter({ oauthMetadata, resourceServerUrl: resource })); // RFC 9728
const auth = requireBearerAuth({
  verifier,
  requiredScopes: ["orders:read"],
  resourceMetadataUrl: getOAuthProtectedResourceMetadataUrl(resource),
  expectedResource: resource, // omit it and tokens for other services are accepted
});
const node = toNodeHandler(createMcpHandler(createServer));
app.all("/mcp", auth, (req, res) => void node(req, res, req.body));
```

Step-up for one tool: `registerTool(name, { ..., scopeChallenge: requireScopes("orders:write") }, handler)`
answers 403 before the handler runs. Identity in a handler: `ctx.http?.authInfo`
(undefined on stdio). Without Express, `requireBearerAuth` and `oauthMetadataResponse` from
`@modelcontextprotocol/server` do the same on `Request`/`Response`.

## Wiring: Python

```python
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError

RESOURCE = "https://mcp.example.com/mcp"


class JwtVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        claims = await verify_jwt(token)  # yours: PyJWT + PyJWKClient, checks iss and exp
        if claims is None:
            return None  # -> 401
        aud = claims.get("aud") or []
        audiences = [aud] if isinstance(aud, str) else aud
        return AccessToken(
            token=token,
            client_id=claims.get("azp") or claims["sub"],
            subject=claims["sub"],
            scopes=claims.get("scope", "").split(),
            expires_at=claims["exp"],
            resource=RESOURCE if RESOURCE in audiences else None,
        )


mcp = MCPServer(
    "orders",
    token_verifier=JwtVerifier(),
    auth=AuthSettings(
        issuer_url="https://auth.example.com",  # plain strings: AnyHttpUrl() adds a slash
        resource_server_url=RESOURCE,
        required_scopes=["orders:read"],
        validate_token_resource=True,  # unset = tokens for other services are accepted
    ),
)


@mcp.tool()
async def orders_refund(order_id: str) -> str:
    """Refund an order. Needs the orders:write scope."""
    caller = get_access_token()
    if caller is None or "orders:write" not in caller.scopes:
        raise ToolError("This needs the orders:write scope. Ask the user to reconnect with it.")
    return f"refunded {order_id} for {caller.subject}"
```

The SDK serves the RFC 9728 document and both challenges. `required_scopes` gates the whole
endpoint; per-tool scopes are your own check, as above. `custom_route` handlers are never
authenticated.

## Client ID Metadata Documents

The client's `client_id` IS an HTTPS URL (with a path) serving its metadata:

```json
{
  "client_id": "https://client.example.com/oauth/client-metadata.json",
  "client_name": "Example MCP Client",
  "redirect_uris": ["http://127.0.0.1:3000/callback"],
  "token_endpoint_auth_method": "none",
  "grant_types": ["authorization_code", "refresh_token"],
  "response_types": ["code"]
}
```

The AS fetches it (guard that fetch against SSRF), checks that `client_id` equals the URL,
caches it, and shows `client_name` and the redirect host on consent; warn on localhost-only
redirects, which anyone on the machine can claim. Advantages over DCR: no open registration
endpoint, a stable identity, one `client_id` across authorization servers.

## IdP notes

- Create an API/resource entity whose identifier equals your canonical resource URI where
  the IdP allows it, so `aud` comes out right; enable authorization code + PKCE; define
  read and write scopes. Where the identifier has its own form, check that form in the
  verifier instead.
- **Microsoft Entra** (`login.microsoftonline.com/.../openid-configuration`, read
  2026-12-23): no `code_challenge_methods_supported`, no `registration_endpoint`, no CIMD.
  Conforming clients must refuse it as is. Options: pre-registered clients that tolerate it,
  or an authorization layer in front that publishes complete metadata.
- **Auth0** issuers end in `/`: the `authorization_servers` entry has to as well.
- **GitHub** (`https://github.com/login/oauth`) lists S256 only in the RFC 8414 document at
  the inserted path, not in the OIDC one at the appended path: the lookup order matters.
- Multi-tenant: one metadata document per logical server URL; audience per tenant only if
  the URLs differ.

## Flow summary

```
Client → MCP server:  POST /mcp (no token)
MCP server → Client:  401 + WWW-Authenticate(resource_metadata, scope)
Client:               GET protected resource metadata → GET AS metadata, check issuer
Client → AS:          authorize (PKCE S256, resource=<canonical URI>, scopes)
AS → Client:          code + iss → client checks iss → token (aud = canonical URI)
Client → MCP server:  POST /mcp, Authorization: Bearer <token>   [every request]
MCP server:           verify sig/exp/iss/aud/scope → serve; 403 challenge to step up
```
