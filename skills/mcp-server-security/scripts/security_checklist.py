#!/usr/bin/env python3
"""Run the deterministic slice of the MCP server security checklist over a repo.

Usage:
    python3 security_checklist.py --repo PATH
    python3 security_checklist.py --self-test

Machine-checkable items are verified and reported PASS/FAIL; judgment items are
printed as TODO for the reviewing human/agent. Findings name file and line, never
the matched secret. Exit 0 = no FAIL, 1 = at least one FAIL, 2 = bad arguments.

Checks (tracked files plus new ones git does not ignore; every file outside a git repo):
  F lockfile present when a manifest exists (package-lock/pnpm-lock/yarn.lock/bun.lock,
    uv.lock/poetry.lock/Pipfile.lock/pylock.toml, or requirements*.txt where every
    requirement is pinned with == or @)
  F auto-updating installs: '@latest', 'npx -y pkg' without a version, and client
    configs whose npx/bunx/uvx args name an unpinned package
  F .env, .env.<stage> or key files tracked or not ignored (.env.example is fine)
  F obvious secret literals (heuristic regexes)
  F Docker base images without a tag or digest, or tagged :latest
  T TODO items: confirmation+idempotency on destructive tools, two-layer input
    validation, audit store separation, rate limits/kill switches, output
    fencing, sandbox profile, description-drift scanning in CI
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

SECRET_RES = [
    (re.compile(r"\b(sk|rk)[-_][A-Za-z0-9_-]{20,}"), "API-key-shaped literal"),
    (re.compile(r"\b(ghp_|gho_|ghs_|github_pat_|xox[abprs]-)[A-Za-z0-9_-]{20,}"), "access token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}"), "AWS access key ID"),
    (re.compile(r"-----BEGIN ([A-Z]+ )*PRIVATE KEY-----"), "private key material"),
    (
        re.compile(
            r"(?i)(api_key|apikey|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9+/_-]{16,}['\"]"
        ),
        "hardcoded credential assignment",
    ),
]
TEXT_SUFFIXES = {
    ".py", ".ts", ".mts", ".cts", ".js", ".mjs", ".cjs", ".tsx", ".jsx", ".json",
    ".yaml", ".yml", ".toml", ".env", ".md", ".sh", "",
}  # fmt: skip
INSTALL_SUFFIXES = {".json", ".md", ".yaml", ".yml", ".sh", ""}
NPX_YES = re.compile(r"\bnpx\s+(?:-y|--yes)\s+(\S+)")
RUNNERS = {"npx", "bunx", "uvx"}
LOCKS_NODE = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock"}
LOCKS_PY = {"uv.lock", "poetry.lock", "Pipfile.lock", "pylock.toml"}
REQUIREMENTS = re.compile(r"^requirements.*\.txt$")
KEY_FILE = re.compile(r"(_rsa|_ed25519|_ecdsa|\.pem|\.p12|\.pfx)$")
ENV_SAMPLE = re.compile(r"\.(example|sample|template|dist)$")
TODOS = [
    "destructive tools: confirmation gate + idempotency key + honest destructiveHint",
    "two-layer validation: schema at protocol boundary, business rules in handlers",
    "audit events for every tool call to a store separate from the app DB; no secrets in logs",
    "per-tool rate limits, per-identity cost quotas, kill switch per tool",
    "external/tool-fetched content fenced in delimiters + injection-screened before return",
    "runtime sandbox: non-root container, minimal FS + egress allowlist",
    "tool-description drift detection (hash or scanner) wired into CI",
    "SSRF guards on every URL-fetching tool (scheme/host allowlist, private ranges blocked)",
]


def repo_files(repo: Path) -> list[Path]:
    try:
        # --others: before the first commit nothing is tracked, and an empty scan is no pass
        out = subprocess.run(
            ["git", "-C", str(repo), "ls-files", "-z", "-c", "-o", "--exclude-standard"],
            capture_output=True,
            check=True,
        )
        paths = [repo / f for f in out.stdout.decode(errors="surrogateescape").split("\0") if f]
    except (subprocess.CalledProcessError, FileNotFoundError):
        skip = {".git", "node_modules", ".venv", "dist"}
        paths = [p for p in repo.rglob("*") if not skip & set(p.relative_to(repo).parts)]
    # ls-files also lists files deleted from the working tree, and submodule folders
    return [p for p in paths if p.is_file()]


def is_pinned(spec: str) -> bool:
    """`pkg@1.2.3`, `@scope/pkg@1.2.3` and `pkg==1.2` are pinned; a bare name or range is not."""
    version = re.split(r"==|@", spec.strip("'\"`").removeprefix("@"), maxsplit=1)[1:]
    return bool(version and re.match(r"v?\d", version[0]))


def config_installs(node) -> Iterator[str]:
    """Package specs that npx/bunx/uvx would download, from a parsed client config."""
    if isinstance(node, dict):
        args = node.get("args")
        runner = Path(str(node.get("command", ""))).name
        if runner in RUNNERS and isinstance(args, list):
            specs = [str(a) for a in args if not str(a).startswith("-")]
            if specs and not specs[0].startswith((".", "/", "$")):
                yield specs[0]
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            yield from config_installs(child)


def unpinned_requirements(text: str) -> bool:
    lines = [ln.split("#")[0].split(";")[0].strip() for ln in text.splitlines()]
    return any(ln and not ln.startswith("-") and not re.search(r"==|\s@\s", ln) for ln in lines)


def scan_text(path: Path, text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Return (auto-updating installs, secret-shaped literals) as (line, reason)."""
    installs, secrets = [], []
    dockerfile = path.name.lower().startswith(("dockerfile", "containerfile"))
    stages: set[str] = set()
    for n, line in enumerate(text.splitlines(), 1):
        if dockerfile:
            m = re.match(r"\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", line, re.I)
            if m and m[1] != "scratch" and m[1].lower() not in stages and "$" not in m[1]:
                tag = m[1].rsplit("/", 1)[-1].partition(":")[2]
                if tag == "latest" or (not tag and "@sha256:" not in m[1]):
                    installs.append((n, "base image not pinned"))
            stages |= {m[2].lower()} if m and m[2] else set()
        elif path.suffix in INSTALL_SUFFIXES:
            npx = NPX_YES.search(line)
            if "@latest" in line or (npx and not is_pinned(npx[1])):
                installs.append((n, "unpinned install"))
        lowered = line.lower()
        if "example" not in lowered and "placeholder" not in lowered:
            secrets += [(n, why) for rx, why in SECRET_RES if rx.search(line)]
    if path.suffix == ".json" and not installs:
        try:
            specs = [s for s in config_installs(json.loads(text)) if not is_pinned(s)]
        except (ValueError, RecursionError):
            specs = []
        installs += [(0, f"client config runs unpinned {s}") for s in specs]
    return installs, secrets


def run(repo: Path) -> list[tuple[bool, str]]:
    files = repo_files(repo)
    names = {p.name for p in files}
    results: list[tuple[bool, str]] = []

    def note(items: list[str], message: str) -> None:
        detail = f" - {len(items)} hit(s): " + "; ".join(items[:5]) if items else ""
        results.append((not items, message + detail))

    if "package.json" in names:
        results.append((bool(LOCKS_NODE & names), "Node manifest has a lockfile"))
    requirements = [p for p in files if REQUIREMENTS.match(p.name)]
    if "pyproject.toml" in names or requirements:
        loose = [
            str(p.relative_to(repo))
            for p in requirements
            if unpinned_requirements(p.read_text(encoding="utf-8", errors="replace"))
        ]
        locked = bool(LOCKS_PY & names) or (bool(requirements) and not loose)
        why = "" if locked else f" - not pinned: {', '.join(loose) or 'no lock file'}"
        results.append((locked, f"Python manifest has a lock or fully pinned requirements{why}"))

    keys = [
        str(p.relative_to(repo))
        for p in files
        if KEY_FILE.search(p.name)
        or (re.match(r"^\.env(\.|$)", p.name) and not ENV_SAMPLE.search(p.name))
    ]
    note(keys, ".env/key files kept out of git")

    installs, secrets = [], []
    for p in files:
        dockerfile = p.name.lower().startswith(("dockerfile", "containerfile"))
        if (p.suffix not in TEXT_SUFFIXES and not dockerfile) or p.stat().st_size > 1_000_000:
            continue
        found = scan_text(p, p.read_text(encoding="utf-8", errors="replace"))
        for target, hits in zip((installs, secrets), found, strict=True):
            target += [f"{p.relative_to(repo)}{f':{n}' if n else ''} ({why})" for n, why in hits]
    note(installs, "no auto-updating installs")
    note(secrets, "no secret-shaped literals in scanned files")
    return results


def self_test() -> None:
    assert is_pinned("@acme/x@1.2.3") and is_pinned("mcp-x==1.0")
    assert not any(map(is_pinned, ("@acme/x", "x@latest", "x@^1.2")))
    fake = "sk-ant-api03-" + "A" * 40  # built at run time: no key-shaped literal in this file
    good = {
        "README.md": "Run `npx -y @acme/x@1.2.3`.\n",
        "pyproject.toml": "[project]\n",
        "requirements.txt": "mcp==2.4.0 ; python_version > '3.10'\n# comment\n",
        ".env.example": "KEY=\n",
        "Dockerfile": "FROM node:24-slim AS build\nFROM build\n",
        "a b/ünï.py": "KEY = os.environ['KEY']\nrisk_assessment_of_many_things = 'task-aaaaaaaaaaaaaaaaaaaaaaaa'\n",
        "cfg.json": '{"mcpServers":{"x":{"command":"npx","args":["-y","@acme/x@1.2.3"]}}}',
    }
    bad = {
        "README.md": "Run `npx -y @acme/x`.\n",
        "requirements.txt": "mcp\n",
        ".env.production": "KEY=1\n",
        "Dockerfile": "FROM --platform=linux/amd64 node:latest\n",
        "Dockerfile.prod": "FROM node\n",
        "a b/ünï.py": f"KEY = '{fake}'\n",
        "cfg.json": '{"mcpServers":{"x":{"command":"npx","args":["-y","@acme/x"]}}}',
        "gone.py": "",
    }
    with tempfile.TemporaryDirectory() as tmp:
        for name, tree in (("good", good), ("bad", bad)):
            repo = Path(tmp) / name
            for rel, text in tree.items():
                (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                (repo / rel).write_text(text, encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        (Path(tmp) / "bad" / "gone.py").unlink()  # tracked but deleted: must not crash the run
        fresh = Path(tmp) / "fresh"
        subprocess.run(["git", "init", "-q", str(fresh)], check=True)
        assert main(["--repo", str(fresh)]) == 2  # nothing to scan is never a pass
        (fresh / "new.py").write_text(f"KEY = '{fake}'\n", encoding="utf-8")
        (fresh / ".gitignore").write_text(".env\n", encoding="utf-8")
        (fresh / ".env").write_text("KEY=1\n", encoding="utf-8")
        assert [ok for ok, _ in run(fresh)] == [True, True, False]  # an uncommitted key counts
        assert all(ok for ok, _ in run(Path(tmp) / "good")), run(Path(tmp) / "good")
        results = run(Path(tmp) / "bad")
        assert not any(ok for ok, _ in results), results
        report = "\n".join(m for _, m in results)
        assert "3 hit(s)" not in report and "4 hit(s)" in report, report  # README, 2 images, config
        assert fake not in report, "a report must not print the secret it found"
    print("self-test ok")


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        self_test()
        return 0
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--repo", required=True, type=Path)
    repo = ap.parse_args(argv).repo.resolve()
    if not repo.is_dir():
        print(f"ERROR: not a directory: {repo}", file=sys.stderr)
        return 2
    if not repo_files(repo):
        print(f"ERROR: no files to scan in {repo}", file=sys.stderr)
        return 2
    results = run(repo)
    for ok, message in results:
        print(f"{'PASS' if ok else 'FAIL'}  {message}")
    print("\nTODO (judgment items - verify and record dispositions):")
    for t in TODOS:
        print(f"  [ ] {t}")
    fails = sum(not ok for ok, _ in results)
    print(
        f"\n{'FAIL' if fails else 'OK'}: {fails} failure(s), {len(results) - fails} pass(es), {len(TODOS)} todo(s)"
    )
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
