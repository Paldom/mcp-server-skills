<p align="center">
  <img src="assets/icon.svg" alt="MCP Server Skills icon: a server with stacked slots" width="112"/>
</p>

# MCP Server Skills

**Six skills that take a coding agent from "we want an MCP server" to one that is designed, built on the current SDKs, secured, tested with real agents, and shipped.**

[Quick start](#quick-start) · [Skills](#skills) · [Why it helps](#why-not-just-ask-the-agent) · [End to end](#one-goal-end-to-end) · [Limits](#limits)

[![CI](https://github.com/Paldom/mcp-server-skills/actions/workflows/ci.yml/badge.svg)](https://github.com/Paldom/mcp-server-skills/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![skills.sh](https://skills.sh/b/Paldom/mcp-server-skills)](https://skills.sh/Paldom/mcp-server-skills)

> 🧭 **design the tools** → 🛠️ **build** → 🔑 **add auth** → 🛡️ **harden** → 🧪 **test with agents** → 🚀 **ship**

[Agent Skills](https://agentskills.io) for developers who connect their API, database or product to Claude, Cursor, VS Code and other clients over the [Model Context Protocol](https://modelcontextprotocol.io), in TypeScript or Python. The protocol and both official SDKs had a breaking release in July 2026, so many examples an agent has learned from no longer fit. These skills carry the current rules, code that was run against the current SDKs, and scripts that catch the usual mistakes.

## What you get

- 🎯 **Tools an agent picks correctly.** A few outcome-level tools with clear descriptions, not one per API endpoint.
- 🧱 **Code that runs on today's SDKs.** TypeScript `@modelcontextprotocol/server` 2.x and Python `mcp` 2.x, spec revision 2026-07-28, 2025 clients still served.
- 🔐 **Auth that refuses the wrong token.** OAuth 2.1 with the audience check that both SDKs leave off by default.
- 🛡️ **Guardrails in code.** Defences for tool poisoning, prompt injection, SSRF and token theft, plus a checklist script for CI.
- 🧪 **Proof that agents succeed with it.** Eval suites with checkable answers, tool-selection tests, load tests.
- 📦 **A clean release.** Stateless hosting, telemetry, `.mcpb` bundles, and a `server.json` the MCP Registry accepts.

## Quick start

You need Node.js for `npx`, an agent that reads Agent Skills (Claude Code, Codex, Cursor and others), and `python3` 3.10 or newer for the bundled checks.

```bash
npx skills add Paldom/mcp-server-skills
```

Then ask in plain words, or call a skill by name:

```text
we have an OpenAPI spec with 80 endpoints, which MCP tools should it become?
build an MCP server in Python that searches our ticket system
/mcp-server-auth put our Okta login in front of the remote server
/mcp-server-security review this server before customers get it
```

| Other ways to install | Command |
| --- | --- |
| Specific agents | `npx skills add Paldom/mcp-server-skills -a claude-code -a codex` |
| GitHub CLI 2.90 or newer | `gh skill install Paldom/mcp-server-skills` |
| One skill, pinned to a release | `gh skill install Paldom/mcp-server-skills mcp-server-auth --pin v0.3.1` |
| Claude Code plugin | `/plugin marketplace add Paldom/mcp-server-skills`, then `/plugin install mcp-server-skills@mcp-server-skills` |

## Skills

Each one works on its own. Install all six, or only the one you need.

| Skill | Use it when | What you get | Try |
| --- | --- | --- | --- |
| [`mcp-server-design`](skills/mcp-server-design/) | You decide what the server exposes, or agents pick the wrong tool | A short tool list with names, descriptions, schemas, paging and error texts, checked by a linter | `/mcp-server-design turn openapi.json into tools` |
| [`mcp-server-implementation`](skills/mcp-server-implementation/) | You write, port or debug the server code | A working TypeScript or Python server over stdio or HTTP, with errors the model can act on and nothing stray on stdout | `/mcp-server-implementation port server.py to the v2 SDK` |
| [`mcp-server-auth`](skills/mcp-server-auth/) | A remote server needs login, or clients fail with 401 or 403 | Token checks, discovery metadata and scopes against your identity provider, plus a probe for the public endpoints | `/mcp-server-auth why can't clients sign in?` |
| [`mcp-server-security`](skills/mcp-server-security/) | You expose a server to others, or want to run someone else's | A threat review with fixes in code, and a CI checklist for pinning, secrets and tracked keys | `/mcp-server-security review this repo` |
| [`mcp-server-testing`](skills/mcp-server-testing/) | You need to know whether agents get their work done with it | Protocol checks, an agent eval suite with checkable answers, tool-selection tests, load tests, CI gates | `/mcp-server-testing write evals for our server` |
| [`mcp-server-deployment`](skills/mcp-server-deployment/) | You host, monitor, package or publish it | A stateless deployment with health checks and tracing, an `.mcpb` bundle, a validated registry entry | `/mcp-server-deployment list us in the MCP registry` |

## Why not just ask the agent

It will write something that looks right. These are places where code from memory goes wrong today, checked on 23 December 2026 against the current SDKs, tools and the registry's source:

| What usually gets written | What happens | The skill that covers it |
| --- | --- | --- |
| `from mcp.server.fastmcp import FastMCP` | `ModuleNotFoundError` on a fresh `pip install mcp`; the class is `MCPServer` now | `implementation` |
| The SDK's bearer auth with a token verifier and no more | A valid token for *another* service is accepted: the audience check is off by default ([TypeScript](https://github.com/advisories/GHSA-rvq5-wwqv-78pq), [Python](https://github.com/advisories/GHSA-w4fh-qvv9-3v23)) | `auth` |
| `host="0.0.0.0"` so the container is reachable | The Python SDK silently stops checking `Host` and `Origin` | `security` |
| `throw new Error(...)` in a TypeScript tool | The raw message goes to the model, internal host names included | `implementation` |
| The full official conformance run as a CI gate | It fails for a correct server, because most scenarios call test tools yours does not have | `testing` |
| A `version` next to a Docker image in `server.json` | `mcp-publisher validate` passes, then the registry refuses the publish: the version belongs in the image tag | `deployment` |

## One goal, end to end

For a new server, [docs/setup-prompt.md](docs/setup-prompt.md) has one goal to paste. It runs the six skills in order and stops at a check after each:

1. **[Required]** Design: the tool list passes the surface linter.
2. **[Required]** Build: every tool and one error path each answer in the MCP Inspector.
3. **[Optional]** Auth, for remote servers: the endpoint probe passes and a token for another service is refused.
4. **[Required]** Harden: the security checklist passes and every open item has a written answer.
5. **[Required]** Test: protocol scenarios pass and the agent evals have a baseline.
6. **[Afterward]** Ship: packaging and `server.json` are ready. Publishing waits for your go-ahead, because a registry entry can be hidden but never erased.

The goal never commits or pushes.

## Limits

- Servers only. Building MCP *clients* or hosts is out of scope.
- Working code covers TypeScript and Python. The design, auth, security, testing and deployment rules apply to other SDKs, the snippets do not.
- MCP moves fast. Facts carry the date they were checked; if a skill is months old, its first step is to compare with the live spec.
- The checks are deterministic scripts with narrow jobs. A clean security checklist is not an audit, and the auth probe cannot prove the audience check without a real token.
- Effect on agent results is not measured yet. Every skill ships graded cases for it, see [docs/evals.md](docs/evals.md).
- Want a single skill from Anthropic instead? [`mcp-builder`](https://github.com/anthropics/skills/tree/main/skills/mcp-builder) covers design, code and evals, and includes a runnable eval harness. This set covers its concepts, rewritten, and adds auth, security, deployment and Python SDK v2.

## Repository structure

```
skills/           # the six skills: SKILL.md, references/, scripts/, evals/
docs/             # setup prompt, eval method, authoring guide, README standard
scripts/          # the gate: validator, eval scorer, live-eval harness
skills.sh.json    # groupings for the skills.sh page
.claude/          # hooks and the bundled add-skill / publish-repo skills
.claude-plugin/   # plugin and marketplace manifests
.local/           # gitignored working area
```

Agent instructions are in [AGENTS.md](AGENTS.md). `make check` runs the full gate, and CI runs it on every PR.

## Contributing and support

Contributions are welcome: [CONTRIBUTING.md](CONTRIBUTING.md) has the skill-proposal process and the PR checklist, and the [Code of Conduct](CODE_OF_CONDUCT.md) applies. Questions go to [SUPPORT.md](SUPPORT.md), bugs and proposals to the [issue templates](../../issues/new/choose), security problems privately as [SECURITY.md](SECURITY.md) describes.

## License

[MIT](LICENSE) © 2026 Paldom

<!-- attribution:start -->
---

[![Built with skillskit](https://img.shields.io/badge/built%20with-skillskit-F5A623)](https://github.com/Paldom/skillskit)

Scaffolded with [skillskit](https://github.com/Paldom/skillskit) — eval-first Agent
Skills tooling. This line is yours to delete; nothing checks for it.
<!-- attribution:end -->
