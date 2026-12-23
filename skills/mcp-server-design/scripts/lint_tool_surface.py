#!/usr/bin/env python3
"""Lint an MCP tool surface, proposed or already served.

Usage:
    python3 lint_tool_surface.py TOOLS_JSON
    python3 lint_tool_surface.py --self-test

TOOLS_JSON holds a JSON array of tool objects, an object with a "tools" array, or a
saved tools/list response ({"result": {"tools": [...]}}, what the Inspector CLI
prints with --format json). Each tool: {"name": ..., "description": ...,
"inputSchema": {...}} (inputSchema optional at design time).

Checks (spec revision 2026-07-28; the spec words the name rules as SHOULD, but
clients drop or mangle names outside them):
  E name matches ^[A-Za-z0-9_.-]{1,128}$ (SEP-986) and is unique
  E description present and >= 40 chars
  E inputSchema, when present, is an object type and every property states a type
    (type, enum, const, $ref, or anyOf/oneOf/allOf)
  W name not snake_case or missing a shared service prefix
  W description lacks when-to-use guidance ("use when"/"use this"/"not for")
  W tool count > 15 (split by domain/permission/performance)
  W all arguments wrapped in one object param, or nesting deeper than one level
  W constrained-looking string params without enum
Exit 0 = no error, 1 = at least one E, 2 = unreadable input.
"""

import json
import re
import sys

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
SNAKE_RE = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)*$")
ENUMISH = {"status", "state", "type", "kind", "format", "mode", "level", "priority"}
TYPED = {"type", "enum", "const", "$ref", "anyOf", "oneOf", "allOf"}


def resolve(prop, defs: dict) -> dict:
    """Follow a local $ref and unwrap `X | null`, the shapes SDK-generated schemas use."""
    if not isinstance(prop, dict):
        return {}
    ref = prop.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        return resolve(defs.get(ref.removeprefix("#/$defs/")), {})  # {}: a cycle ends here
    options = [o for o in prop.get("anyOf") or [] if o != {"type": "null"}]
    return resolve(options[0], defs) if len(options) == 1 else prop


def check_schema(tool: str, schema: dict) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    if schema.get("type") != "object":
        return [f"{tool}: inputSchema.type must be 'object'"], []
    props = schema.get("properties") or {}
    defs = schema.get("$defs") or {}
    for pname, raw in props.items():
        if not isinstance(raw, dict) or not TYPED & raw.keys():
            errors.append(f"{tool}.{pname}: property missing a type")
            continue
        p = resolve(raw, defs)
        if p.get("type") == "object":
            inner = [resolve(v, defs) for v in (p.get("properties") or {}).values()]
            if not inner:
                warnings.append(
                    f"{tool}.{pname}: untyped object param - the model must guess its keys"
                )
            elif len(props) == 1:
                warnings.append(
                    f"{tool}.{pname}: every argument is wrapped in one object - flatten to top-level params"
                )
            elif any(v.get("type") == "object" for v in inner):
                warnings.append(
                    f"{tool}.{pname}: schema nested >1 level - flatten to top-level typed params"
                )
        if p.get("type") == "string" and not {"enum", "const"} & p.keys() and pname in ENUMISH:
            warnings.append(f"{tool}.{pname}: looks constrained ('{pname}') but has no enum")
    if "additionalProperties" not in schema:
        warnings.append(f"{tool}: consider additionalProperties:false to reject unknown fields")
    return errors, warnings


def lint(tools: list[dict]) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    names = [str(t.get("name") or "") for t in tools]
    for t, name in zip(tools, names, strict=True):
        if not NAME_RE.match(name):
            errors.append(
                f"{name or '<unnamed>'}: name must match [A-Za-z0-9_.-], 1-128 chars (SEP-986)"
            )
        elif not SNAKE_RE.match(name):
            warnings.append(f"{name}: not snake_case - the convention most servers use")
        desc = str(t.get("description") or "").strip()
        if len(desc) < 40:
            errors.append(
                f"{name}: description missing or <40 chars - descriptions are the model's routing prompt"
            )
        elif not re.search(r"\b(use (when|this|for)|not for|do not use)\b", desc, re.I):
            warnings.append(f"{name}: description has no when-to-use / not-for guidance")
        if "inputSchema" in t:
            schema = t["inputSchema"]
            e, w = check_schema(name, schema if isinstance(schema, dict) else {})
            errors += e
            warnings += w
    errors += [
        f"{d}: duplicate tool name" for d in sorted({n for n in names if names.count(n) > 1})
    ]
    if len(tools) > 15:
        warnings.append(
            f"{len(tools)} tools - above the ~5-15 heuristic; split by domain, permission, or performance profile"
        )
    prefixes = {n.split("_", 1)[0] for n in names if SNAKE_RE.match(n)}
    if len(tools) > 2 and len(prefixes) > 1:
        warnings.append(
            f"multiple name prefixes {sorted(prefixes)} - one shared service prefix avoids cross-server collisions"
        )
    return errors, warnings


def find_tools(data) -> list[dict] | None:
    for key in ("result", "tools"):
        if isinstance(data, dict) and key in data:
            data = data[key]
    ok = isinstance(data, list) and data and all(isinstance(t, dict) for t in data)
    return data if ok else None


def self_test() -> None:
    text = "Search tickets by free text. Use when the user asks for tickets."

    def one(schema: dict) -> tuple[list[str], list[str]]:
        base = {"type": "object", "additionalProperties": False}
        return lint([{"name": "tickets_search", "description": text, "inputSchema": base | schema}])

    # `cursor: str | None = None` as the Python SDK emits it is typed, not an error
    optional = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}
    assert one({"properties": {"cursor": optional}}) == ([], [])
    args = {"type": "object", "properties": {"email": {"type": "string"}}}
    wrapped = {"$defs": {"Args": args}, "properties": {"args": {"$ref": "#/$defs/Args"}}}
    assert one(wrapped)[0] == [] and "wrapped in one object" in one(wrapped)[1][0]
    assert one({"properties": {"q": {"description": "?"}}})[0], "an untyped property is an error"
    assert one({"properties": {"filters": {"type": "object"}}})[1]
    assert one({"properties": {"status": {"type": "string"}}})[1]
    assert lint([{"name": "a b", "description": None, "inputSchema": None}])[0]
    assert find_tools({"result": {"tools": [{"name": "x"}]}}) == [{"name": "x"}]
    assert find_tools(["x"]) is None and find_tools({"tools": []}) is None
    print("self-test ok")


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        self_test()
        return 0
    if len(argv) != 1:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        with open(argv[0], encoding="utf-8-sig") as fh:
            tools = find_tools(json.load(fh))
    except (OSError, ValueError) as e:
        print(f"ERROR: cannot read tools JSON: {e}", file=sys.stderr)
        return 2
    if tools is None:
        print("ERROR: expected a non-empty array of tool objects", file=sys.stderr)
        return 2
    errors, warnings = lint(tools)
    for w in warnings:
        print(f"WARN  {w}")
    for e in errors:
        print(f"ERROR {e}")
    print(
        f"{'FAIL' if errors else 'OK'}: {len(errors)} error(s), {len(warnings)} warning(s) across {len(tools)} tool(s)"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
