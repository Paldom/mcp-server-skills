#!/usr/bin/env python3
"""Gate an MCP Registry server.json before `mcp-publisher publish`.

Usage:
    python3 check_server_json.py SERVER_JSON [--package-json PATH]
    python3 check_server_json.py --self-test

Offline checks, following the 2025-12-11 schema and the official registry's rules
(preview). `mcp-publisher validate` checks only the schema side of them online; the
per-package rules below otherwise show up as a refused publish:
  E parseable JSON object with name, description, version
  E name is reverse-DNS namespaced (io.github.<Owner>/<server> or com.example/<server>);
    GitHub owners keep their capitals
  E description over 100 characters (the registry rejects it)
  E version is a range or "latest"
  E none of packages[] / remotes[] / an https websiteUrl
  E every package has registryType, identifier, transport.type; npm/pypi/nuget/cargo
    also version; oci carries the version in its tag instead; mcpb has fileSha256
  E every remote is streamable-http or sse with an https url
  E --package-json given and its mcpName != server.json name
  W version not semver-shaped; description < 20; $schema missing or not official
  W sse transport (deprecated); env vars that look secret without isSecret: true
  W package version differs from the server version
Exit 0 = no error, 1 = at least one E, 2 = bad arguments.
"""

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9-]*(\.[A-Za-z0-9-]+)+/[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$"
)
RANGE_RE = re.compile(r"^\s*[\^~<>=]|\|\||\s-\s|(^|\.)[xX*](\.|$)|^latest$")
VERSIONED = {"npm", "pypi", "nuget", "cargo"}


def check_package(where: str, p: dict, server_version: str) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    rtype, version = p.get("registryType"), str(p.get("version") or "")
    errors += [f"{where}: missing {f}" for f in ("registryType", "identifier") if not p.get(f)]
    if not (p.get("transport") or {}).get("type"):
        errors.append(f"{where}: missing transport.type (e.g. stdio)")
    if rtype in VERSIONED and not version:
        errors.append(f"{where}: missing version")
    if version and RANGE_RE.search(version):
        errors.append(f"{where}: version {version!r} is not one exact version")
    elif version and version != server_version:
        warnings.append(f"{where}: version {version} differs from server version {server_version}")
    if rtype == "oci":
        if version:
            errors.append(
                f"{where}: oci packages carry the version in the identifier tag, not here"
            )
        if not re.search(r":[^/:]+$|@sha256:", str(p.get("identifier") or "")):
            errors.append(f"{where}: oci identifier needs a tag or digest")
    if rtype == "mcpb" and not re.fullmatch(r"[a-f0-9]{64}", str(p.get("fileSha256") or "")):
        errors.append(f"{where}: mcpb needs fileSha256 (openssl dgst -sha256 FILE)")
    for ev in p.get("environmentVariables") or []:
        name = str(ev.get("name", ""))
        if re.search(r"(?i)key|token|secret|password", name) and not ev.get("isSecret"):
            warnings.append(f"{where} env {name}: looks secret but isSecret is not true")
    return errors, warnings


def check(sj: dict) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    name, desc = str(sj.get("name") or ""), str(sj.get("description") or "")
    version = str(sj.get("version") or "")
    errors += [f"missing {f}" for f in ("name", "description", "version") if not sj.get(f)]
    if name and not NAME_RE.match(name):
        errors.append(f"name {name!r} is not reverse-DNS namespaced (e.g. io.github.you/server)")
    if len(desc) > 100:
        errors.append(f"description is {len(desc)} characters - the registry rejects over 100")
    elif desc and len(desc) < 20:
        warnings.append(f"description is only {len(desc)} characters - say what the server does")
    if version and RANGE_RE.search(version):
        errors.append(f"version {version!r} is a range or alias - publish one exact version")
    elif version and not re.match(r"^\d+\.\d+\.\d+", version):
        warnings.append(f"version {version!r} is not semver-shaped")
    if "static.modelcontextprotocol.io/schemas/" not in str(sj.get("$schema") or ""):
        warnings.append("$schema missing or not the official schema URL - pin one to catch drift")

    packages, remotes = sj.get("packages") or [], sj.get("remotes") or []
    if not (packages or remotes or str(sj.get("websiteUrl") or "").startswith("https://")):
        errors.append("no packages[], remotes[] or https websiteUrl - nothing to install or open")
    for i, p in enumerate(packages):
        e, w = check_package(f"packages[{i}]", p, version)
        errors += e
        warnings += w
    for i, r in enumerate(remotes):
        if r.get("type") not in {"streamable-http", "sse"}:
            errors.append(f"remotes[{i}]: unknown transport type {r.get('type')!r}")
        elif r["type"] == "sse":
            warnings.append(f"remotes[{i}]: sse transport is deprecated - prefer streamable-http")
        if not str(r.get("url") or "").startswith("https://"):
            errors.append(f"remotes[{i}]: url must be https ({r.get('url')!r})")
    return errors, warnings


def read_object(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def self_test() -> None:
    base = {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": "io.github.Acme/tickets",  # GitHub owners keep their capitals
        "description": "Search and manage Acme tickets.",
        "version": "1.0.0",
    }
    stdio = {"transport": {"type": "stdio"}}
    npm = {"registryType": "npm", "identifier": "@acme/t", "version": "1.0.0"} | stdio
    oci = {"registryType": "oci", "identifier": "ghcr.io/acme/t:1.0.0"} | stdio
    mcpb = {"registryType": "mcpb", "identifier": "https://github.com/a/t.mcpb"} | stdio
    assert check(base | {"packages": [npm, oci, mcpb | {"fileSha256": "a" * 64}]}) == ([], [])
    assert check(base | {"websiteUrl": "https://acme.example"}) == ([], [])
    for broken in (
        {"packages": []},
        {"packages": [npm], "description": "x" * 101},
        {"packages": [npm], "version": "^1.0.0"},
        {"packages": [npm], "name": "acme/tickets"},
        {"packages": [npm | {"version": "latest"}]},
        {"packages": [npm | {"transport": None}]},
        {"packages": [oci | {"version": "1.0.0"}]},
        {"packages": [oci | {"identifier": "ghcr.io/acme/t"}]},
        {"packages": [mcpb]},
        {"remotes": [{"type": "http", "url": "https://acme.example/mcp"}]},
        {"remotes": [{"type": "streamable-http", "url": "http://acme.example/mcp"}]},
    ):
        assert check(base | broken)[0], broken
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "sérver .json"
        f.write_text("[]", encoding="utf-8")
        assert main([str(f)]) == 1
    print("self-test ok")


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        self_test()
        return 0
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("server_json", type=Path)
    ap.add_argument("--package-json", type=Path)
    args = ap.parse_args(argv)
    try:
        sj = read_object(args.server_json)
        errors, warnings = check(sj)
        if args.package_json:
            mcp_name = read_object(args.package_json).get("mcpName")
            if mcp_name != sj.get("name"):
                errors.append(
                    f"package.json mcpName {mcp_name!r} != server.json name {sj.get('name')!r} (registry verification fails)"
                )
    except (OSError, ValueError, AttributeError, TypeError) as e:
        print(f"ERROR cannot read the manifest: {e}")
        return 1
    for w in warnings:
        print(f"WARN  {w}")
    for e in errors:
        print(f"ERROR {e}")
    print(f"{'FAIL' if errors else 'OK'}: {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
