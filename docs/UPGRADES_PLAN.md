# AgentForge upgrades: Security, Model intelligence, Databases, General intelligence + MCP

Status: Phases 0-7 implemented (2026-11-22). Acceptance status: docs/UPGRADES_STATUS.md. Evolution of the existing product, not a rebuild. Local inference / DGX Spark is out of
scope (separate session; its files under `engine/local`, `engine/models`, `engine/runtime`, `exec_service`,
`server/local_api.py` are reused read-only, with at most small additive hooks that are called out below).

## 1. Audit: what exists today

| Role in the spec | Where it lives | Notes |
|---|---|---|
| Orchestrator / API server | `server/app.py` (FastAPI, `/api/v1`, bearer auth, BYOK header, SSE), `server/pipeline.py` (`Pipeline`: plan -> build BE‖FE -> review -> checkpoint -> visual QA -> preview -> optional deploy), `server/state.py` (`RunRecord`, events, persistence) | One fixed pipeline: every request is an app build. No request classification. |
| Planner | `engine/planner/agent.py` (+ `validate.py`, `schemas.py`, `artifacts.py`) | JSON plan + OpenAPI 3.1; validated deterministically; 3 attempts. |
| Backend engine | `engine/agents/backend.py`, `backend_checks.py`, `templates/backend` | FastAPI + SQLite + pytest; file-block output protocol; iterates with self-checks. |
| Frontend engine | `engine/agents/frontend.py`, `frontend_checks.py`, `frontend_context.py` (typed client), `visual.py` (Playwright QA) | React 19 + TS + Vite, locked `package.json` (no new deps in generated apps). |
| Reviewer / Integrator | `engine/reviewer/agentforge.py` (deterministic verdict), `checks.py`, `analysis.py` (model RCA, never changes verdict), `checkpoint.py`, `rollback.py` | `security` = bandit, **advisory only**, backend Python only. |
| Decision model | `engine/router/policy.py` `decide()` | Expected-cost routing over 3 slots with health, budget, premium reserve, context-fit check. |
| Push / pull model | `server/pipeline.py` checkpoint/rollback (git tags `stage-*-green`), follow-ups via `git archive` | |
| Deployment agent | `engine/agents/deploy*.py`, `deploy_platform.py` | GitHub publish only, off by default, has its own secret scan before push. |
| Model router | `engine/router/*`, `config/models.toml`, `config/profiles/web-nemotron.toml` (A=Super, B=Beam, C=Nano) | Task-type -> slot, capability scores, cost, latency (`slow`), circuit breaker, budget caps. **No tool calling**, **no allowlist** of permitted models. |
| Skills | `engine/skills` + `skills/*/SKILL.md` (local session) | Markdown instruction modules for the local agent only. |
| General agent loop | `engine/runtime/loop.py` `AgentRuntime` (local session) | Tool loop with evidence-based final status and approvals; bound to the local tool list (`SPEC_BY_NAME`). |
| Security agent | — | Missing. |
| DB ecosystem | — | Generated apps use SQLite only; no adapters, no Supabase. |
| MCP | — | Missing. |
| Evaluation | `scripts/bench_*.py`, `docs/benchmark/*` (round 2: 9/15 verified, $0.144 / verified app) | Full-system benchmark; reusable for before/after. |

### Bugs, duplication and bottlenecks found

1. **`GET /runs/{id}/files` and `/download` walk `node_modules`.** `base.rglob("*")` traverses every file and filters
   afterwards (`server/app.py` `files`, `download`). A built frontend has tens of thousands of files in
   `frontend/node_modules`: slow listing, high memory. Fix: `os.walk` with directory pruning.
2. **Router logs every event body** (`router._emit` -> `log.info(json.dumps(ev)[:2000])`), including `model_call_ok`
   with the whole budget snapshot: log bloat on long runs. Fix: debug level for bodies, one-line info.
3. **`idem` idempotency map grows forever** (`server/app.py`). Fix: bounded LRU.
4. **Duplicated logic:** file-block parsing (`FILE_RE`/`parse_output`) and `_restore` snapshots exist in both
   `backend.py` and `frontend.py`; `<think>`/fence stripping regexes exist in router and planner; three different
   token estimators. Prompts are single monolithic strings per agent (no versioning, no shared modules).
5. **Security is advisory and Python-only**: nothing scans the generated frontend, secrets, dependencies or config,
   and nothing gates deploy on security (only the Deploy agent's own pre-push secret scan).
6. ~~No model allowlist~~ (corrected during Phase 2: `RouterConfig` already rejects banned-origin model ids via
   `is_banned_model`; dashboard routing preferences can only choose among the three configured slots).
7. **Router has no tool-calling path**, so any tool-using cloud agent would have to bypass budgets and health.
8. Preview processes are only stopped on shutdown / restart of the same run (minor; documented, not changed).

## 2. Design principles for this work

- Additive modules, wired into the existing pipeline at clear points; the Reviewer verdict stays deterministic and
  unchanged. The Security gate is a **separate** gate (deploy), not a change to the build verdict.
- Evidence over opinion: every security, DB and task result comes from an executed tool. A model may explain or
  propose fixes; it can never mark a finding resolved or a project secure.
- Secrets: one server-side, write-only `SecretStore` (`data/secrets/`, gitignored) used by DB connections and MCP
  servers. APIs return only `{set: true, hint: "…abcd"}`. Never logged, never sent to the browser.
- No new Python runtime dependencies: Supabase via its HTTPS Management API (httpx is already a dependency), MCP
  client implemented on JSON-RPC (stdio + streamable HTTP) with stdlib/httpx.

## 3. Phases, files and acceptance

### Phase 1 — Security Intelligence (`engine/security/`)
- `models.py` Severity (critical/high/medium/low/info), `Finding` (id, name, category, file, line, component,
  severity, explanation, impact, evidence (redacted), remediation, verification_status
  open|fixed_unverified|verified_fixed|accepted_risk|false_positive, tool), `SecurityReport`, `RiskAcceptance`.
- `kb.py` knowledge base for the 22 categories (CWE/OWASP mapping, impact, remediation, how to verify).
- `scanners/`: `secrets.py` (regex + entropy, redacted evidence), `python_static.py` (bandit + AST rules: SQL
  string building, `shell=True`, path traversal, SSRF, unsafe deserialisation, debug, wildcard CORS with
  credentials, mutating routes missing auth vs contract security), `js_static.py` (XSS sinks, `eval`, secrets /
  service-role keys in frontend, token storage, `target=_blank`), `php_static.py`, `deps.py` (lockfiles, unpinned
  versions, install scripts, typosquats; online CVE lookup via OSV only under a network-allowed policy, otherwise
  reported as *not executed*), `config.py` (Dockerfile, compose, CI workflows, `.env` files, cookies, headers),
  `ai_agents.py` (prompt injection sinks, model output to exec/shell, MCP configs: inline tokens, unpinned `npx`,
  root filesystem access), `malware.py` (obfuscated exec, reverse shells, miners, remote-fetching install scripts),
  `dynamic.py` (safe localhost-only probes of the generated backend: security headers, unauthenticated access to
  protected operations, SQLi/XSS/path-traversal canaries looking for 500s, stack traces and reflection).
- `policy.py` web vs non-web project detection and policy (network allowed only for web projects or with explicit
  authorisation).
- `agent.py` `SecurityAgent`: threat assessment (from contract + plan, before build), scan, optional model triage
  (router task `security_triage`, explanation only), remediation (`security_fix` -> builders, re-scan verifies),
  `release_gate()` (unresolved Critical blocks unless a documented `RiskAcceptance` exists). Report wording never says
  "secure"; it says "no unresolved findings from the executed tools" and lists what was not executed.
- Pipeline: threat model -> builder instructions (security-aware building); after approval a `security` stage scans;
  Critical/High findings go to one repair round with the same rules as visual QA (re-review must approve, else
  rollback). Deploy preconditions call the release gate.
- API: `GET /runs/{id}/security`, `POST /runs/{id}/security/scan`, `POST /runs/{id}/security/findings/{fid}/accept`,
  `GET /security/kb`. CLI: `scripts/security_scan.py <path>`.
- Tests: vulnerable fixture project (SQLi, XSS, hard-coded secret, `shell=True`, missing auth, wildcard CORS+creds,
  malicious postinstall) -> each detected; fixed fixture -> verified; gate blocks/unblocks.

### Phase 2 — Model intelligence
- `engine/prompts/`: versioned modules (`modules/*.md`) + `roles.toml` (role -> ordered modules per version).
  **v1 reproduces today's prompts byte-for-byte** (regression-safe baseline); **v2** adds security, backend
  architecture (validation, error handling, logging, pagination, indexes), frontend accessibility / performance /
  multi-page cohesion. `AF_PROMPT_VERSION` selects; run records store the version used.
- Router: new task types (`security_triage`, `security_fix`, `general_task`, `db_design`, `classify_request`);
  `allowed_models` guard (blocked-origin patterns refused unless the profile sets `benchmark_only = true`);
  optional tool calling through `router.call(..., tools=...)` with the same budget/health/fallback logic;
  per-model performance stats (latency p50/p95, success rate, tokens, cost) aggregated from run events.
- Perf/bug fixes 1–3 above; shared file-block parser.
- Eval: `scripts/eval_agents.py` reuses the benchmark app set but runs only the BE and FE agents against fixed
  contracts (no planner variance), scoring correctness (checks), tests, security findings, lint, integration,
  latency, cost; `--prompt-version v1|v2`. **Costs model budget: run only after approval** (est. ≈ $0.10–0.20 per
  app per version; 5 apps × 2 versions ≈ $1.5–2).

### Phase 3 — Databases (`engine/db/`)
- `adapters/base.py` protocol (test, inspect, query(read-only by default), plan/apply migration, history, types,
  capabilities); `sqlite.py` (real, local); `supabase.py` (Management API: SQL, schema inspection, migrations,
  TS types, RLS/policies, auth config, storage buckets, edge functions list; diagnostics via advisors/logs where the
  API allows); `catalog.py` registers Firebase, Neon, MongoDB Atlas, Postgres, MySQL, Prisma, Drizzle with honest
  `available: false` until implemented. `recommend.py` rules-based recommendation (Supabase not forced).
- `migrations.py`: destructive-statement detection (DROP/TRUNCATE/DELETE without WHERE/DROP COLUMN/type changes) ->
  explicit confirmation token; local migration history; RLS lint (tables without RLS, `using (true)` policies).
- `design.py`: requirements/contract -> schema + migrations + RLS policies + types (deterministic from the plan's
  contract schemas, model-assisted refinement optional).
- API `/db/*` (adapters, recommend, connections CRUD, test, inspect, query, migrations plan/apply, types, verify CRUD
  in a scratch table). **Supabase live verification needs the user's access token + project ref**; without them the
  Supabase adapter is tested against recorded API shapes only and reported as unverified.
- Limitation: generated app backends stay SQLite in this phase; switching generated backends to Supabase/Postgres
  needs a template change (follow-up).

### Phase 4 — General intelligence (`engine/orchestrator/`)
- `classify.py` deterministic classifier (+ optional Nano fallback) -> category, complexity, required agents/tools.
- `plan.py` decomposition into steps with dependencies; `executor.py` runs independent steps in parallel, shares a
  bounded structured context; routes to Pipeline (app build), SecurityAgent, DB agent, MCP, or the general agent.
- General agent: `AgentRuntime` (existing loop) driven by a `RouterAdapter` (cloud Nebius via ModelRouter, budgets
  apply) and a `GeneralToolbox` (task-folder files, CSV/JSON analysis, SVG charts, Markdown/HTML documents,
  SSRF-guarded web fetch, approved MCP tools, Python execution only through the sandbox runner with approval).
  Small additive hook in `engine/runtime/loop.py`: use the toolbox's own spec map when it has one.
- API `/tasks*` with SSE events, approvals, files. Verification per task type (files exist, numbers recomputed).

### Phase 5 — MCP (`engine/mcp/`)
- `protocol.py` JSON-RPC client; transports `stdio` and `streamable_http` (SSE responses handled).
- `registry.py` (servers, per-tool permission allow/ask/deny, tool-definition hash pinning: a changed tool definition
  resets to `ask`), `catalog.py` (GitHub, Supabase, Context7, Playwright, Figma, Firebase, Docker, n8n: description,
  tools, auth needs, permissions, config fields, docs URL), `security.py` (output sanitising + injection flagging,
  argument secret scan, filesystem/egress guards, timeouts, minimal env), `manager.py` (connect, health, discover,
  call with permission/approval, JSONL execution log).
- Preconfigured ≠ authorised: catalogue entries start disconnected; tokens go to the SecretStore through the UI.
  OAuth-only remotes (Figma remote, Supabase remote) are listed with the token-based alternative.
- Tests: a real stdio MCP test server in `tests/` (real protocol, not mocked); live connection to a public server
  only with the user's OK (it downloads/executes a package or calls an external service).

### Phase 6 — Integration + UI (`web/`)
- New pages in the current visual identity: Security (reports, findings, accept risk, re-scan, gate), Models
  (routing per task type, prompt version, performance), Databases (connections, Supabase connect, schema,
  migrations, verify), MCP (marketplace, custom servers, tools/permissions, logs), Tasks (general task interface,
  agent execution monitor). Nav entries added to `AppShell` (additive).
- Contract: new paths appended to `contracts/agentforge-openapi.yaml`.

### Phase 7 — Testing
- pytest for every module; vitest for each page; E2E on a separate port with the browser pane (no paid model calls
  unless approved); regression: full existing suite, cloud run path, deploy preconditions, local-mode untouched.

## 4. Risks and dependencies
- Shared files with the local-mode session: `server/app.py`, `contracts/…yaml`, `web/src/App.tsx`, `AppShell.tsx`,
  `endpoints.ts`. All edits additive; new routers live in their own modules (`server/*_api.py`).
- Generated-app dependencies are locked (no Framer Motion / Three.js inside generated apps without a template
  change and an npm install; the prompt only uses them where the template allows).
- Credentials: Supabase / GitHub / Figma / n8n flows cannot be verified live without the user's accounts.
- Costs: the FE/BE eval and any live build run spend Nebius budget and need approval.
