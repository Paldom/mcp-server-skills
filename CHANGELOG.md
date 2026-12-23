# Changelog

All notable changes to this repository's skills are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning: [SemVer](https://semver.org) on the plugin manifest
(breaking skill-interface change → major, new skill → minor, fix → patch).

## [Unreleased]

## [0.3.1] - 2026-12-23

### Changed
- `mcp-server-design` now also loads for short design questions, such as "should this be a tool or
  a resource?". Measured live against the old description (Claude Sonnet 5.6): it missed 1 of 8
  unseen requests, the old one 7 of 8, and neither loaded when it should not.

## [0.3.0] - 2026-12-23

All six skills now target MCP spec revision 2026-07-28 and the v2 SDKs (TypeScript
`@modelcontextprotocol/server`, Python `mcp` 2.x), which replaced the versions they were
written for. Servers that must stay on v1 are covered too.

### Added
- `mcp-server-implementation`: how to choose between SDK v2 and v1, a v1 to v2 map for each
  language, asking the user mid-call without a server-to-client request, state across calls
  without sessions, and what clients on 2025 revisions still need.
- `mcp-server-auth`: working token-check code for both SDKs, the discovery fields that
  Microsoft Entra, Auth0 and GitHub publish differently, and a test for tokens meant for
  another service.
- `mcp-server-security`: state-handle hijacking, tampered `requestState`, answers delivered to
  the wrong client, and DNS rebinding.
- `mcp-server-testing`: Inspector CLI commands with their exit codes, testing in both protocol
  eras, load tests with the Inspector, a one-command snapshot of the tool surface.
- `mcp-server-deployment`: ownership markers and version rules per package type, publishing from
  CI, and a stop before the permanent `publish` step.
- Every bundled script has a `--self-test`. `lint_tool_surface.py` also reads a saved
  `tools/list` response, so a running server can be linted.
- Graded quality cases for all six skills.
- `mcp-server-implementation`: three routing cases for moving to SDK v2, measured live. The
  existing description loads on all of them, so a new one was tested and not adopted.

### Changed
- Code samples are for SDK v2, and each was run before it was included.
- Telemetry follows the OpenTelemetry conventions for MCP that the SDKs emit, instead of
  names of our own.
- The conformance suite is used with the scenarios a product server can pass. Most of the others
  call test tools that only SDK fixtures have, so the earlier "suite green" goal was out of
  reach for a correct server.
- README rewritten: what each skill is for, what you get, where code from memory goes wrong.
- Reviewer notes in the eval files that described the previous spec and SDKs were updated.
- skillskit 0.4 tooling: live evals against a real agent and stricter checks.
- `docs/setup-prompt.md` uses the v2 SDKs and no longer publishes to the registry on its own.

### Fixed
- `check_stdio_hygiene.py` reported "OK" without scanning anything when the path held a folder
  named `build` or `dist`, or was a single file. It flagged correct Python (multi-line
  `print(..., file=sys.stderr)`, docstrings, a default `logging.basicConfig`) and missed
  `StreamHandler(sys.stdout)`, `console.dir` and `.mts` files.
- `check_auth_endpoints.py` failed correct servers: it missed lower-case `www-authenticate`
  headers, as Python servers send them, authorization servers with a path such as GitHub's,
  metadata served only at the URL in the challenge, and servers whose bot filter refuses
  Python's default user agent.
- `check_server_json.py` refused valid manifests (GitHub owners with capitals, Docker and MCPB
  packages) and passed ones the registry rejects (long descriptions, version ranges, a missing
  transport or hash).
- `lint_tool_surface.py` called optional parameters from the Python SDK untyped, and did not
  notice when all arguments were wrapped in one object.
- `lint_eval_suite.py` rejected True/False questions for naming their own answer.
- `security_checklist.py` passed a repository with no commits without scanning it, missed
  unpinned packages in client configs, unpinned `requirements.txt`, untagged Docker images,
  `.env.production` and current API-key formats, failed on pinned `npx -y pkg@1.2.3`, and crashed
  when a tracked file was deleted.
- The k6 load-test template sent requests that a Python server answers with 400 and a
  TypeScript server treats as 2025 traffic.
- The MCPB manifest sample failed `mcpb validate`.

### Security
- Minimum SDK versions raised above releases with published advisories: TypeScript v2 2.3 and
  v1 1.32, Python v2 2.2 and v1 1.30. The earlier pins allowed affected versions.
- `mcp-server-auth` says that both SDKs accept tokens issued for another service until the
  audience check is switched on. Upgrading alone does not do it.
- `mcp-server-security` warns that binding to `0.0.0.0` switches off the Python SDK's `Host` and
  `Origin` checks, and that the TypeScript SDK sends the message of any thrown error to the model.
- `check_auth_endpoints.py` opens http(s) URLs only and does not fetch from a plain-http
  authorization server, whatever the metadata of the probed server says.
- `npx` commands in the skills name a version.

## [0.2.0] - 2026-08-31

### Added
- Adopted the current skillskit gate: executed trigger evals scoring every trigger
  prompt against every skill description (rank-1 routing accuracy 82.0%), a security
  scan over skill content and bundled scripts, ruff lint and format, README-shape
  validation, pre-commit hooks and a write-time lint hook.

### Changed
- Skill descriptions sharpened where the eval gate showed a sibling outranking a
  skill on its own trigger prompts, or a stated non-trigger matching better than any
  trigger. Fixes changed the scope boundary, not just the wording.

### Fixed
- Findings the new lint gate surfaced in this repo's own scripts, fixed at the
  source; where a rule was wrong for a line it is suppressed there with its reason.

### Added
- `mcp-server-design`: designs an MCP server's tool/resource/prompt surface — outcome-oriented consolidation, tool budget, SEP-986 naming, descriptions-as-prompts, flat typed schemas, pagination contracts, agent-readable errors; ships a deterministic surface linter.
- `mcp-server-implementation`: implements MCP servers on the official TS/Python SDKs — current registration APIs, both transports (stdio hygiene, Streamable HTTP wire contract), isError vs protocol errors, structured output, progress/cancellation; ships a stdio-hygiene checker and per-language reference implementations.
- `mcp-server-auth`: implements MCP authorization as an OAuth 2.1 resource server — RFC 9728/8414 discovery, PKCE, RFC 8707 audience validation, scope step-up, CIMD-first client registration, no-token-passthrough and confused-deputy rules; ships a discovery-endpoint probe.
- `mcp-server-security`: hardens MCP servers against the documented attack taxonomy (tool poisoning, rug pulls, injection via tool results, session hijacking, SSRF, command injection, supply chain, denial of wallet) with guardrails-in-code, idempotency, audit stores, sandboxing, kill switches; ships a deterministic CI checklist runner.
- `mcp-server-testing`: tests and evaluates MCP servers — Inspector protocol passes, the official conformance suite, ~10-question verifiable agent evals with transcript-driven description iteration, tool-selection classification evals, CI regression gates, load-test patterns; ships an eval-suite linter.
- `mcp-server-deployment`: deploys, operates, and distributes MCP servers — stateless scaling with session externalization, per-tool observability, health probes, canary rollouts, MCPB bundles, MCP Registry publishing, semver + protocol compatibility practice; ships a server.json gate.
- Repository scaffolded from the skills template.
