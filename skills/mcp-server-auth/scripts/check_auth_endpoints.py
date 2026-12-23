#!/usr/bin/env python3
"""Probe an MCP server's OAuth discovery surface (RFC 9728 + RFC 8414/OIDC).

Usage:
    python3 check_auth_endpoints.py SERVER_URL [--insecure]
    python3 check_auth_endpoints.py --self-test

SERVER_URL is the MCP endpoint (e.g. https://host/mcp or http://127.0.0.1:3000/mcp).
Read-only probes, no credentials sent, http(s) only:
  1. tools/list without a token    -> expect 401 with a WWW-Authenticate Bearer
                                       challenge (resource_metadata= is the good path)
  2. protected resource metadata   -> at the challenge's URL or a well-known path:
                                       JSON with resource + authorization_servers;
                                       resource should match the server URL
  3. each authorization server     -> https (loopback excepted), RFC 8414 or OIDC
                                       metadata reachable, issuer identical,
                                       code_challenge_methods_supported has S256
Not covered: whether a token for another audience is refused. That needs a real token.
Exit 0 = no FAIL, 1 = at least one FAIL, 2 = bad arguments.
--insecure skips TLS verification (local dev only).
"""

import argparse
import http.server
import json
import re
import ssl
import sys
import threading
import urllib.error
import urllib.request
from email.message import Message
from urllib.parse import urlsplit

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
MAX_BODY = 1_000_000
# Bot filters in front of public servers answer urllib's default agent with 403
USER_AGENT = {"User-Agent": "mcp-auth-probe/1.0"}
PROBE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/list",
    "params": {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "auth-probe", "version": "0"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    },
}
PROBE_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2026-07-28",
    "Mcp-Method": "tools/list",
}

Results = list[tuple[bool, str]]


def fetch(url: str, ctx=None, body: bytes | None = None, headers: dict | None = None):
    """Return (status, headers, body); status is None when there was no HTTP response.

    The metadata documents name further URLs to fetch, so the scheme is checked here:
    urllib would also open file:// and ftp://.
    """
    if urlsplit(url).scheme not in {"http", "https"}:
        return None, Message(), b"not an http(s) URL"
    req = urllib.request.Request(url, data=body, headers=USER_AGENT | (headers or {}))  # noqa: S310 - scheme checked above
    try:
        with urllib.request.urlopen(req, timeout=10, context=ctx) as r:  # noqa: S310 - scheme checked above
            return r.status, r.headers, r.read(MAX_BODY)
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read(MAX_BODY)
    except (OSError, ValueError) as e:
        return None, Message(), str(e).encode()


def fetch_object(url: str, ctx) -> dict | None:
    status, _, body = fetch(url, ctx)
    try:
        data = json.loads(body) if status == 200 else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def as_metadata_urls(issuer: str) -> list[str]:
    """The order the spec gives clients: path insertion first, then OIDC path appending."""
    parts = urlsplit(issuer)
    origin, path = f"{parts.scheme}://{parts.netloc}", parts.path.rstrip("/")
    urls = [
        f"{origin}/.well-known/oauth-authorization-server{path}",
        f"{origin}/.well-known/openid-configuration{path}",
    ]
    return [*urls, f"{origin}{path}/.well-known/openid-configuration"] if path else urls


def probe_authorization_server(issuer: str, ctx) -> Results:
    parts = urlsplit(issuer)
    if parts.scheme != "https" and parts.hostname not in LOOPBACK:
        return [(False, f"authorization server {issuer} is not https (not fetched)")]
    for url in as_metadata_urls(issuer):
        meta = fetch_object(url, ctx)
        if meta is not None:
            break
    else:
        return [(False, f"no AS metadata for {issuer} (tried RFC 8414 and OIDC paths)")]
    results = [(True, f"AS metadata at {url}")]
    if meta.get("issuer") != issuer:
        # Clients compare the strings as they are, so a stray trailing slash is a real failure
        results.append((False, f"issuer {meta.get('issuer')!r} != {issuer!r} (RFC 8414 s3.3)"))
    methods = meta.get("code_challenge_methods_supported") or []
    results.append(
        ("S256" in methods, f"code_challenge_methods_supported = {methods} (clients need S256)")
    )
    cimd = bool(meta.get("client_id_metadata_document_supported"))
    print(f"INFO  client ID metadata documents {'supported' if cimd else 'not advertised'}")
    return results


def probe(server: str, ctx=None) -> Results:
    status, headers, body = fetch(server, ctx, json.dumps(PROBE).encode(), PROBE_HEADERS)
    if status is None:
        return [(False, f"server unreachable: {server} ({body.decode(errors='replace')})")]
    if status != 401:
        return [(False, f"unauthenticated request -> {status} (expected 401; is auth enforced?)")]
    results = [(True, "unauthenticated request -> 401")]
    # Header names are case-insensitive, and several ASGI servers send them in lower case
    challenge = ", ".join(headers.get_all("WWW-Authenticate") or [])
    link = re.search(r'resource_metadata="?([^",\s]+)', challenge)
    results.append(
        (bool(link), "WWW-Authenticate advertises resource_metadata")
        if link or not challenge
        else (True, f"WWW-Authenticate: {challenge!r} (no resource_metadata=, clients fall back)")
    )
    parts = urlsplit(server)
    well_known = f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource"
    candidates = [well_known + parts.path.rstrip("/"), well_known]
    if link:
        candidates = [link[1]]  # clients use this URL when it is present, so it has to work
    for url in dict.fromkeys(candidates):
        prm = fetch_object(url, ctx)
        if prm is not None:
            break
    else:
        return [*results, (False, f"no protected resource metadata at {' or '.join(candidates)}")]
    results.append((True, f"protected resource metadata at {url}"))
    resource = str(prm.get("resource") or "")
    results.append(
        (
            resource.rstrip("/") == server.rstrip("/"),
            f"resource = {resource!r} (probed {server}; clients and audience checks compare them)",
        )
    )
    servers = prm.get("authorization_servers") or []
    results.append((bool(servers), f"authorization_servers = {servers}"))
    for issuer in servers:
        results += probe_authorization_server(str(issuer), ctx)
    return results


def self_test() -> None:
    assert as_metadata_urls("https://as.example/t1")[0] == (
        "https://as.example/.well-known/oauth-authorization-server/t1"
    )
    assert fetch("file:///etc/hosts")[0] is None
    routes: dict[str, dict] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def reply(self, code: int, doc: dict, **headers: str) -> None:
            self.send_response(code)
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(json.dumps(doc).encode())

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            link = f'Bearer resource_metadata="{base}/prm"'
            self.reply(401, {}, www_authenticate=link)  # lower case, as uvicorn sends it

        def do_GET(self) -> None:
            self.reply(200 if self.path in routes else 404, routes.get(self.path, {}))

        def log_message(self, *args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        prm = {"resource": f"{base}/mcp", "authorization_servers": [f"{base}/tenant1"]}
        meta = {"issuer": f"{base}/tenant1", "code_challenge_methods_supported": ["S256"]}
        routes.update({"/prm": prm, "/.well-known/oauth-authorization-server/tenant1": meta})
        assert all(ok for ok, _ in probe(f"{base}/mcp")), probe(f"{base}/mcp")
        meta["issuer"] += "/"
        assert [ok for ok, _ in probe(f"{base}/mcp")].count(False) == 1
        prm["authorization_servers"] = ["file:///etc/hosts", "http://as.example"]
        assert [ok for ok, _ in probe(f"{base}/mcp")].count(False) == 2
    finally:
        server.shutdown()
    print("self-test ok")


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        self_test()
        return 0
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("server_url")
    ap.add_argument("--insecure", action="store_true")
    args = ap.parse_args(argv)
    parts = urlsplit(args.server_url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        ap.error("SERVER_URL must be an http(s) URL")
    ctx = ssl._create_unverified_context() if args.insecure else None  # noqa: S323 - only when the caller passes --insecure; the default context verifies
    results = probe(args.server_url, ctx)
    for ok, message in results:
        print(f"{'PASS' if ok else 'FAIL'}  {message}")
    fails = sum(not ok for ok, _ in results)
    print(f"{'FAIL' if fails else 'OK'}: {fails} failure(s) across {len(results)} check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
