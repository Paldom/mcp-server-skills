#!/usr/bin/env python3
"""Find stdout writes that corrupt MCP stdio framing.

Usage:
    python3 check_stdio_hygiene.py PATH [PATH...]     files or directories
    python3 check_stdio_hygiene.py --self-test

Scans first-party Python/JS/TS sources for writes to stdout, the usual cause of
"works in terminal, Connection closed in the client". Python is parsed, JS/TS is
matched line by line. Dependency and build dirs below PATH are skipped
(node_modules, .venv, dist, build). Findings print as file:line; triage each one:
route it to stderr, use a logger, or delete it.

Exit 0 = clean, 1 = findings, 2 = bad arguments or nothing to scan.

Heuristic, not a proof: it cannot see writes inside dependencies, dynamic calls, or a
child process that inherits stdout. A clean run plus an Inspector session is the gate.
"""

import ast
import re
import sys
import tempfile
from pathlib import Path

SKIP_DIRS = {"node_modules", ".venv", "venv", ".git", "dist", "build", "__pycache__", ".tox"}
JS_SUFFIXES = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"}
JS_PATTERNS = [
    (
        re.compile(
            r"console\.(log|info|debug|table|dir|dirxml|group|groupCollapsed|count|timeLog|timeEnd)\s*\("
        ),
        "console method that writes to stdout - use console.error",
    ),
    (re.compile(r"process\.stdout\.write"), "process.stdout.write"),
]
PY_STDOUT = re.compile(r"^sys\.(__stdout__|stdout)(\.buffer)?\.(write|writelines)$")
PY_PRINTERS = {"print": "file", "pprint": "stream", "pp": "stream", "pprint.pprint": "stream"}


def scan_python(source: str) -> list[tuple[int, str]]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = ast.unparse(node.func)
        kwargs = {k.arg: ast.unparse(k.value) for k in node.keywords}
        to_stdout = {"sys.stdout", "sys.__stdout__"}
        if func in PY_PRINTERS:
            # `**kwargs` may carry the stream, so a call that has it is not a certain write
            target = kwargs.get(PY_PRINTERS[func], "?" if None in kwargs else "None")
            if target in to_stdout | {"None"}:
                found.append((node.lineno, f"{func}() without {PY_PRINTERS[func]}=sys.stderr"))
        elif PY_STDOUT.match(func):
            found.append((node.lineno, func))
        elif func.rsplit(".", 1)[-1] in {"basicConfig", "StreamHandler"}:
            args = {ast.unparse(a) for a in node.args} | set(kwargs.values())
            if args & to_stdout:
                found.append((node.lineno, f"{func} logs to stdout - pass sys.stderr"))
    return found


def scan_js(source: str) -> list[tuple[int, str]]:
    return [
        (n, why)
        for n, line in enumerate(source.splitlines(), 1)
        if not line.lstrip().startswith(("//", "*", "/*"))
        for rx, why in JS_PATTERNS
        if rx.search(line)
    ]


def scan(root: Path) -> tuple[int, list[str]]:
    """Return (files scanned, findings). Skip-dirs count only below `root`."""
    if root.is_file():
        paths = [root]
    else:
        paths = [
            p
            for p in sorted(root.rglob("*"))
            if not SKIP_DIRS & set(p.relative_to(root).parts[:-1])
        ]
    scanned, findings = 0, []
    for path in paths:
        if not path.is_file() or path.suffix not in JS_SUFFIXES | {".py"}:
            continue
        scanned += 1
        try:
            source = path.read_text(encoding="utf-8-sig", errors="replace")
            hits = scan_python(source) if path.suffix == ".py" else scan_js(source)
        except (OSError, SyntaxError, ValueError) as e:
            findings.append(f"{path}: cannot be scanned, check it by hand ({e})")
            continue
        lines = source.splitlines()
        findings += [f"{path}:{n}: {why}\n    {lines[n - 1].strip()[:120]}" for n, why in hits]
    return scanned, findings


def self_test() -> None:
    clean = (
        "import logging, sys\n"
        "logging.basicConfig(level=logging.INFO)\n"  # the root logger defaults to stderr
        'print(f"{len([1])} items", file=sys.stderr)\n'
        'print(\n    "multi-line",\n    file=sys.stderr,\n)\n'
        'def f():\n    """Never call print("x") here."""\n'
    )
    assert scan_python(clean) == []
    dirty = (
        "import logging, sys\nprint('x')\nprint('x', file=sys.stdout)\n"
        "logging.basicConfig(stream=sys.stdout)\nlogging.StreamHandler(sys.stdout)\n"
        "sys.stdout.buffer.write(b'x')\n"
    )
    assert [n for n, _ in scan_python(dirty)] == [2, 3, 4, 5, 6]
    js = 'console.error("ok");\n// console.log("comment")\nconsole.dir({});\nconsole.log("x");\n'
    assert [n for n, _ in scan_js(js)] == [3, 4]
    with tempfile.TemporaryDirectory() as tmp:
        # A parent called `build`, a space and a non-ASCII name must not hide a finding
        src = Path(tmp) / "build" / "my äpp" / "src"
        (src / "node_modules").mkdir(parents=True)
        (src / "server.py").write_text("print('boom')\n", encoding="utf-8")
        (src / "node_modules" / "dep.js").write_text("console.log(1)\n", encoding="utf-8")
        assert [scan(src)[0], len(scan(src)[1])] == [1, 1]
        assert len(scan(src / "server.py")[1]) == 1  # a single file is scanned too
        assert scan(src / "node_modules" / "..")[0] == 1
        assert main([str(src / "node_modules" / "missing")]) == 2
        (src / "empty").mkdir()
        assert main([str(src / "empty")]) == 2  # nothing scanned is never a pass
    print("self-test ok")


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        self_test()
        return 0
    if not argv or argv[0].startswith("-"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    total, findings = 0, []
    for root in map(Path, argv):
        if not root.exists():
            print(f"ERROR: no such path: {root}", file=sys.stderr)
            return 2
        scanned, found = scan(root)
        total += scanned
        findings += found
    if not total:
        print("ERROR: no Python, JavaScript or TypeScript file found to scan", file=sys.stderr)
        return 2
    print("\n".join([*findings, f"{'FAIL' if findings else 'OK'}: {len(findings)} finding(s)"]))
    print(f"scanned {total} file(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
