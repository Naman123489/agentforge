# Upgrades status: Security, Model intelligence, Databases, General intelligence, MCP

Plan: docs/UPGRADES_PLAN.md. Date: 2026-11-22. Nothing committed. Local inference / DGX Spark untouched (separate work).

## What was built

| Area | Code | API | UI |
|---|---|---|---|
| Security agent | `engine/security/` (models, kb with 22 categories, scanners: secrets, patterns (JS/TS, PHP, malware, LLM/agent, config, MCP config), python AST + bandit, deps + OSV, safe loopback dynamic probes; agent: threat model, scan, triage, remediation, verification merge, release gate) | `/security/*`, `/runs/{id}/security*` | Security page |
| Pipeline integration | `server/pipeline.py`: threat model -> builder instructions; `security_scan` stage after approval; one repair round for critical/high (re-review must approve, else rollback); deploy gate in `deploy_preconditions` | | Security agent in the run timeline |
| Prompts | `engine/prompts/` modules + `roles.toml`; v1 = original prompts byte-for-byte (sha256 test), v2 adds backend architecture, frontend quality, shared security baseline, planner self-check | `/models/routing` | Models & prompts page |
| Router | task types `security_triage`, `security_fix`, `db_design`, `classify_request`, `general_task`; native tool calling through `router.call(tools=...)` with the same budgets/fallback; dashboard slot preferences (A/B/C only); log bloat fix | `/models/routing`, `/models/performance` | routing table, prompt versions, per-model/per-agent performance |
| Databases | `engine/db/`: SQLite adapter, Supabase adapter (Management API, PAT), migration analysis (destructive -> SQL-bound confirm token, RLS lint), history, contract -> schema + RLS, recommendation, CRUD verification | `/db/*` | Databases page |
| General tasks | `engine/orchestrator/`: classifier + decomposition, task manager (parallel independent steps, bounded shared context), router adapter, general toolbox (files, analyze_data, SVG charts, SSRF-guarded web fetch with approval, MCP tools), evidence-based verification | `/tasks*` | Tasks page with agent execution monitor and approvals |
| MCP | `engine/mcp/`: JSON-RPC client (stdio, streamable HTTP + SSE + session), catalogue (GitHub, Supabase, Context7, Playwright, Figma, Firebase, Docker, n8n), policy (allow/ask/deny, sensitive tools never allow, definition pinning, suspicious descriptions denied, argument secret/path guards, untrusted output wrapping + injection flags), manager (dedicated loop, npx version pinning, JSONL log) | `/mcp/*` | MCP page (marketplace, custom server, tools/permissions/try, log) |
| Shared | `engine/secrets_store.py` write-only credential store (or `env:VAR`; platform keys refused) | | |
| Perf/bugs | files/download no longer walk `node_modules`; router logs one line instead of full event bodies | | |

## Acceptance (honest)

| Criterion | Status | Evidence |
|---|---|---|
| Security inspects a real project, finds demonstrable vulns, structured report, fixes + verifies, blocks release on unresolved Criticals | **Met** (repair round itself not exercised live with models) | `tests/security`: vulnerable project -> SQLi, shell injection, missing auth (static + live 2xx without token), XSS sink, AWS key, malicious postinstall; fixed version -> `verified_fixed`, gate opens; deploy refused by gate (`test_deploy_gate.py`). E2E: real scan of benchmark app `run_e1407251431b` (7 tools, 12 operations probed, OSV checked 119 packages): 2 low + 1 info; one false positive found and fixed (xmlns URL). |
| Model intelligence: measurable FE/BE improvement vs baseline; routing still works | **Measured, mixed** (see below) | `data/eval_agents/20261122-010314/REPORT.md`; routing tests pass (66). |
| Database: Supabase connect, schema create/inspect, auth + DB integration, authorised migrations, verification | **Partly**: SQLite path fully verified (API tests + browser E2E: contract -> 4-table schema -> analysed migration -> history -> inspect -> CRUD verified). Supabase adapter tested only against recorded request shapes (MockTransport). | Needs your Supabase personal access token + project ref to verify live. Generated app backends still use SQLite (template change = follow-up). |
| General intelligence: non-dev tasks with tools and verified results | **Met with a scripted model; not yet with a live model** | `tests/test_orchestrator.py`: CSV analysis + chart + report through the real loop and tools, verified outputs; unverifiable claims fail; web fetch approval denial respected; security step without a project is blocked, not faked. A live task costs ~$0.01-0.05; not run without approval. |
| MCP: built-in + custom connectors, discovery/management, permissions + auth, logged execution | **Met for custom (real stdio server); built-ins listed but not connected** | `tests/mcp` (10) with a real stdio server; browser E2E: add custom server, connect (6 tools, suspicious one auto-denied), approved call, log. Built-ins need your accounts and/or `npx` package downloads; none were connected. |
| Regression: Nebius cloud, existing projects, deploy, agents | **Met in tests** | Full Python suite 548 passed, 5 skipped (baseline before this work: 499 passed, 5 skipped); web vitest 54/54, tsc and eslint clean; existing observer page renders; local-mode tests pass (73) after the small runtime hooks. |

## Eval: prompt v1 (baseline) vs v2, 2026-11-22

`scripts/eval_agents.py --versions v1 v2 --apps all`: 6 benchmark apps, the same contracts, one attempt per build (no
Reviewer retries), web-nemotron profile, $0.78 total. Both versions got the Security agent's threat-model requirements.

| Metric | v1 | v2 |
|---|---|---|
| Verified (all required checks) | 6/6 | 5/6 |
| Frontend served with backend | 6/6 | 6/6 |
| Backend tests per app (avg) | 13.2 | 15.3 |
| Security findings high+ / medium | 3 / 6 (real SQL injection in crud-auth) | 0 / 0 |
| Ruff findings per app (avg) | 9.2 | 12.2 |
| Cost per app (avg) | $0.055 | $0.076 |
| Build time per app (avg) | 72 s | 115 s |

v2's one failure (ecommerce) was the frontend stopping early: only a login page was written and App.tsx stayed the
starter template; the backend passed. One run per app, so differences of one app or a few tests are within noise.
The security improvement comes from the backend side. Defaults are unchanged (v1).

## Known limitations / follow-ups
- Generated apps: locked template (no Framer Motion / Three.js / Supabase client inside generated apps without a template change).
- DB design scopes every table to an owner when the contract has auth (a product catalogue gets `owner_id` too): heuristic.
- Supabase/Figma remote MCP servers need OAuth (not implemented); token-based alternatives are listed.
- `npx ...@latest` pinning needs `npm view` (network) on first connect.
- Security triage uses the economy model and is off in tests; the repair round costs one extra builder pass when critical/high findings exist (`AF_SECURITY_REPAIR_ROUNDS=0` disables).

## Files touched outside new modules (all additive)
`server/app.py`, `server/pipeline.py`, `engine/router/{router,task}.py`, `engine/agents/{backend,frontend}.py`, `engine/planner/agent.py`
(prompt composer), `engine/runtime/loop.py` (4 hooks; local mode unchanged), `contracts/agentforge-openapi.yaml` (+46 operations, `security` agent role),
`web/src/{App.tsx,components/shell/AppShell.tsx,lib/agents.ts,api/schema.d.ts}`, `tests/conftest.py` (new).
