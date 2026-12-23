---
name: mcp-server-testing
description: Tests and evaluates MCP servers - Inspector, the official conformance suite, an evaluation harness of realistic tasks with verifiable answers, transcript-driven iteration, tool-selection accuracy, CI regression gates. Use when the user asks to test, evaluate, measure, or build an eval harness for an MCP server or its tool selection. Not for fixing server code, hardening, or unit testing.
---

# mcp-server-testing

An MCP server's quality metric is **agent task success**, not endpoint
coverage. Unit tests catch code bugs; they say nothing about whether an agent
with zero context can pick the right tool and finish a real task. This skill
encodes the missing layers: protocol verification (Inspector + conformance)
and agent evaluation (verifiable tasks + transcript-driven iteration) —
the methodology agents skip, producing servers that "work" and fail in use.

Commands verified 2026-12-23: Inspector 2.20, conformance 0.2.0, spec 2026-07-28.

## When NOT to use

- Fixing the bugs testing finds (stdout pollution, transport, schema code) →
  `mcp-server-implementation`. Rewriting descriptions/surface →
  `mcp-server-design`.
- Security checklists/scans → `mcp-server-security`. Auth flow issues →
  `mcp-server-auth`.
- Generic unit testing of non-MCP code, or choosing LLMs.

## Workflow

### 1. Gate 0 — build, start, in-memory tests

Build passes; the server starts; missing env config fails loudly. Unit-test
business logic as plain functions, then call every tool through an in-process
client (Python `Client(mcp)`, TypeScript `Client` over `handler.fetch`): no port, no
subprocess, and the schema, error and result handling are the real ones. It skips
stdout and HTTP auth, so it never replaces step 2.

### 2. Protocol verification with Inspector

Say which protocol era you test. The Inspector defaults to the 2025 handshake, so
without `--protocol-era modern` the path current clients use stays untested. Run both
if you serve both.

```bash
npx @modelcontextprotocol/inspector@2 --cli node dist/index.js --protocol-era modern \
  --method tools/list --strict
npx @modelcontextprotocol/inspector@2 --cli node dist/index.js --protocol-era modern \
  --method tools/call --tool-name orders_search --tool-arg email=a@example.com --format json
```

For a remote server put `https://host/mcp --transport http` in place of the launch
command; drop `--cli` for the web UI; pass the server's environment with `-e KEY=value`.
The exit codes make the CLI a test tool: `5` the tool answered `isError`, `6` `--strict`
found a schema some clients reject, `3` auth, `4` unreachable, `14` the stdio server
never came up.

Exercise **every** primitive: each tool with valid input, at least one error path
each (expect `isError` with recovery text, not a protocol error or a crash; read the
text for leaked internals), empty results (explanatory text, never nothing), oversized
input. Works-in-Inspector-but-not-in-client points at stdout pollution, paths, or env —
that's `mcp-server-implementation` territory.

### 3. Conformance suite: run the part that fits your server

The official suite is written for SDK test servers: most scenarios call fixtures such as
`test_simple_text`, so a correct product server **fails a full run**. Do not chase that,
and never add the fixtures to a production server. These scenarios need no fixture:

```bash
( for s in tools-list caching http-header-validation dns-rebinding-protection; do
  npx @modelcontextprotocol/conformance@0.2.0 server --url http://127.0.0.1:3000/mcp --scenario $s || exit 1
done )
```

Add `resources-list` / `prompts-list` if you expose those. Without `--spec-version` a
scenario runs at 2026-07-28; for 2025 clients run `server-initialize`, `ping` and
`tools-list` again with `--spec-version 2025-11-25`. `dns-rebinding-protection` is for a
localhost bind. `server-stateless` is worth reading once: ignore checks marked "Not
testable: server does not list the diagnostic tool". HTTP only; stdio has no equivalent.

### 4. Agent evals — the quality gate

Method (full detail + templates: `references/agent-evals.md`):

1. Write **~10 evaluation questions** against real data: independent,
   **read-only**, complex (multi-hop, paraphrased so keyword search can't
   shortcut), each with ONE stable, verifiable answer and a declared format.
2. **Solve each yourself with the tools** before accepting it — unsolved
   questions are diagnostic, wrong answers are poison.
3. Lint the suite: `python3 "${CLAUDE_SKILL_DIR}/scripts/lint_eval_suite.py" evals.xml`
4. Run through an agent harness against the live server; score exact-match;
   record accuracy, tool calls, latency, tokens, and the agent's own feedback.
5. **Read the failing transcripts** — this is where descriptions get fixed.
   Feed transcripts to a coding agent to propose description/schema edits
   (surface rules: `mcp-server-design`), keep a held-out subset, re-run.

### 5. Tool-selection accuracy as a classification eval

When agents pick wrong tools: build prompt→expected-tool pairs, run
selection-only evals offline (cheap, no execution), fix by rewriting
overlapping descriptions — not by prompt-tuning the agent. Add description
overlap detection to CI so a future edit can't silently re-collide two tools.

### 6. Regression gates in CI

Every tool-handler or description change runs: build, in-memory tests, the Inspector
CLI pass, the conformance scenarios above, the eval suite (fail under threshold), a
surface snapshot diff (breaking-change and drift alarm), plus the stdio-hygiene and
security checks the sibling skills provide. The snapshot is one command:

```bash
npx @modelcontextprotocol/inspector@2 --cli node dist/index.js --method tools/list --format json \
  | jq -S .result.tools > tools.snapshot.json
git diff --exit-code tools.snapshot.json
```

A failing eval blocks merge exactly like a failing unit test.

### 7. Load test remote servers

```bash
npx @modelcontextprotocol/inspector@2 --cli https://staging.example.com/mcp --transport http \
  --protocol-era modern --method tools/call --tool-name orders_search --tool-arg email=load@example.com \
  --load --load-concurrency 50 --load-duration 60 --load-max-error-rate 0.01 --load-max-p95 500
```

Exit `10` = a threshold was breached. Use `--load-scenario` for a weighted tool mix that
includes one expensive tool. For k6 or another generator, send the full set of protocol
headers and `_meta`, or the run measures the 2025 path or nothing but 400s: template in
`references/agent-evals.md`. Never against production without the owner's go-ahead, and
never with a tool that writes or spends money.

## Output spec

A tested server: Inspector pass over every primitive incl. error/empty paths, in each
protocol era it serves; the fixture-free conformance scenarios green; an eval suite of
~10 verified questions with a baseline accuracy report (accuracy, tool calls, tokens) and
at least one transcript-driven improvement cycle completed; CI running build + Inspector +
conformance + evals + surface diff; load-test thresholds for remote deployments.

## Gotchas

- **Self-evaluation is near random** — grade eval answers by exact match or a
  *different* session/model, never the agent that produced them.
- Compare against a **no-server baseline** once: if the agent scores the same
  without your server, the server is context tax (redesign, don't ship).
- Answers must be **stable**: no "current"/"latest"/live counts; fixed time
  windows; historical data. Dynamic answers make accuracy noise.
- Don't overfit: descriptions tuned on the full suite memorize it — hold out.
- Eval questions must not require writes; destructive-path testing belongs in
  guardrail regression (a prohibited action must be refused — see
  `mcp-server-security`), run against fixtures.
- Model upgrades shift selection behavior — re-run selection evals when the
  client's default model changes, not just when your code changes.
- The Inspector launches whatever command you give it with your permissions, and
  versions before 0.14.1 (CVE-2025-49596) let a web page do the same. Stay on 2.x.

## Pointers

- `references/agent-evals.md` — question requirements + creation process,
  worked good/bad examples, harness design (agent loop, scoring, report),
  selection-eval format, k6 load-test template, command reference. Read it before
  writing an eval suite.
- `scripts/lint_eval_suite.py` — deterministic eval-suite linter (counts,
  duplicates, stability heuristics, answer-leak check).
