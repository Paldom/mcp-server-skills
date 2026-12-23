# Agent evaluations for MCP servers

Methodology synthesized from Anthropic's `mcp-builder` skill
(github.com/anthropics/skills, Apache-2.0 — rewritten here), Anthropic
engineering guidance, and GitHub's offline-eval practice; verified 2026-12-23.

**Contents:** [Question requirements](#question-requirements) ·
[Good vs bad questions](#good-vs-bad-questions) ·
[Creation process](#creation-process) · [Suite format](#suite-format) ·
[Harness design](#harness-design) · [Report-driven iteration](#report-driven-iteration) ·
[Selection evals](#selection-evals) · [Load-test template](#load-test-template) ·
[CLI reference](#cli-reference)

## Question requirements

Each of the ~10 questions must be:

| Property | Meaning |
| --- | --- |
| Independent | no ordering or shared state between questions |
| Read-only | no writes/mutations; destructive paths are tested as guardrail regressions, not evals |
| Realistic | a task a human user actually brings to this system |
| Complex | multi-hop: each step consumes the previous step's findings; may take dozens of tool calls, paging, old data |
| Un-shortcuttable | paraphrase the target content — a single keyword search must not solve it |
| Stable | answer based on closed/historical facts; fixed date windows; never live counts or "latest" |
| Verifiable | ONE answer checkable by string comparison, format declared in the question ("YYYY-MM-DD", "True or False") |
| Human-readable | prefer names/dates over opaque IDs; vary answer modalities across the suite |

Deliberate tool-choice ambiguity is good (hard decisions are signal); an
unsolvable question or two is acceptable diagnostic; a wrong reference answer
is poison — verify every answer by solving it with the tools yourself first.

## Good vs bad questions

Bad (keyword-shortcuttable, unstable, unverifiable):

> "How many open tickets are there?" (live count — unstable)
> "Find the ticket about login errors." (single keyword search; answer is a list)

Good (multi-hop, stable, single verifiable answer):

> "The incident retro that mentioned a database migration rollback in Q3 2025
> names an on-call engineer. In which month did that engineer author their
> first runbook page? Answer format: YYYY-MM."

## Creation process

1. Study the underlying system's docs (parallelize with subagents if large).
2. Inspect the server's tool list — **without calling the tools yet** and
   without reading the server's source (the eval must reflect the interface,
   not the implementation).
3. Explore read-only with small limits (`limit<10`, pagination) to find rich
   content areas — protect your context; subagents help here too.
4. Draft ~10 questions per the table; declare each answer format.
5. Solve every question with the tools; correct or delete; keep 2-3 held out
   from any description-tuning loop.

## Suite format

XML (compatible with Anthropic's published harness) or JSON:

```xml
<evaluation>
  <qa_pair>
    <question>...multi-hop question... Answer format: YYYY-MM-DD.</question>
    <answer>2025-09-14</answer>
  </qa_pair>
</evaluation>
```

Lint before running: `python3 "${CLAUDE_SKILL_DIR}/scripts/lint_eval_suite.py" evals.xml`.

## Harness design

Agent loop per question: system prompt forces a structured reply
(`<summary>` of steps, `<feedback>` on tool friction, `<response>` = bare
answer, with a NOT_FOUND fallback); the harness connects over
stdio/Streamable HTTP, exposes the server's tools, iterates until the model
answers, then scores `response` by normalized exact match. Collect per
question: correct/incorrect, wall time, tool-call count and sequence, tokens,
and the agent's `feedback` text (it names confusing tools remarkably well).
Anthropic ships a runnable reference harness in its `mcp-builder` skill
(`scripts/evaluation.py`, Apache-2.0). Two things to fix before its first run: it
imports a function that `mcp` 2.x removed, so install it in its own environment with
`mcp>=1.30,<2` (it can still test a v2 server), and its default model is an old one, so
pass a current model with `-m`. Prefer a different model/session than the one under
tuning (self-grading is near random).

## Report-driven iteration

| Symptom in report | Usual fix |
| --- | --- |
| low accuracy, few tool calls | descriptions don't announce capability — rewrite when-to-use |
| low accuracy, many wandering calls | overlapping tools / vague schemas — disambiguate, add "Not for" |
| timeouts, huge payloads | missing pagination/response_format caps |
| wrong-parameter errors | schema too loose — enums, formats, examples |
| agent feedback names a tool | believe it — that description is the bug |

Change descriptions/schemas (rules in `mcp-server-design`), re-run, compare
against the held-out subset to catch overfitting. Stop when held-out accuracy
plateaus — then a no-server baseline run tells you the server's net value.

## Selection evals

Offline, no execution — treat tool choice as classification:

```json
[{ "prompt": "what changed in the last deploy of api-gateway?",
   "expected_tool": "deploys_get_latest" },
 { "prompt": "who owns the payments service?",
   "expected_tool": "services_get_owner" }]
```

Run the prompts against the model with only the tool catalog loaded; score
top-1 selection. Fix failures by rewriting the colliding descriptions, never
by editing eval prompts. Wire into CI with a threshold; description-overlap
detectors catch collisions before they ship.

## Load-test template

The Inspector's `--load` covers most needs (SKILL.md, step 7). With k6, send what a real
2026-07-28 client sends; without these headers and `_meta` a server treats the call as
2025 traffic, or answers 400:

```javascript
import http from "k6/http";
import { check } from "k6";
const VERSION = "2026-07-28";
export const options = {
  vus: 100, duration: "5m",
  thresholds: { http_req_failed: ["rate<0.01"], http_req_duration: ["p(95)<500"] },
};
export default function () {
  const res = http.post("https://mcp.example.com/mcp", JSON.stringify({
    jsonrpc: "2.0", id: 1, method: "tools/call",
    params: {
      name: "orders_search", arguments: { email: "load@example.com" },
      _meta: { "io.modelcontextprotocol/protocolVersion": VERSION,
               "io.modelcontextprotocol/clientCapabilities": {} },
    },
  }), { headers: { "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": VERSION,
                   "Mcp-Method": "tools/call", "Mcp-Name": "orders_search",
                   "Authorization": `Bearer ${__ENV.TOKEN}` } });
  // a failed tool is still HTTP 200, so the status alone proves nothing
  check(res, { ok: (r) => r.status === 200 && !r.body.includes('"isError":true') });
}
```

Include one expensive tool in the mix; identify the limiting resource
(downstream API, DB pool, CPU) in the report, not just pass/fail.

## CLI reference

```bash
npx @modelcontextprotocol/inspector@2 <server-launch-cmd>       # web UI; prints a URL with a token
npx @modelcontextprotocol/inspector@2 --cli --help              # every flag
uv run mcp dev server.py                                        # the same UI for a Python server
npx @modelcontextprotocol/conformance@0.2.0 list --server       # scenarios and the revisions they cover
npx @modelcontextprotocol/conformance@0.2.0 server --url URL --scenario NAME --spec-version 2025-11-25
```

The Inspector needs a current Node 22, 24 or 26. Methods for `--method`: `tools/list`,
`tools/call`, `resources/list`, `resources/read --uri`, `prompts/list`,
`prompts/get --prompt-name`, `initialize`. `--tool-args-json '{...}'` passes nested
arguments. A CI job that must not open a login page adds `--stored-auth-only`.
