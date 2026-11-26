# AgentForge

AgentForge turns a plain-language idea into a working full-stack app. A team of AI agents plans it, builds it, tests it and checks it, and you watch every step live in the dashboard.

- **Planner** writes a plan and an OpenAPI contract before any code exists.
- **Backend agent** (FastAPI + SQLite + pytest) and **Frontend agent** (React 19 + TypeScript + Vite, typed API client) build in parallel against that contract.
- **Reviewer** re-runs every check itself (pytest, a contract test against the running API, `tsc`, `vite build`, browser visual QA). A build counts as verified only when every required check passes, never because a model says so.
- **Security agent** scans each project (static analysis, dependency audit, secret scan) and can block a release on unresolved critical findings.
- **Model Router** picks a model for every call within a per-run token, cost and time budget, and escalates only after failures.
- **Checkpoints** save each green stage and roll back on failure. The optional **Deploy agent** publishes a verified app to GitHub.

Models run on **Nebius Token Factory** (cloud mode). An optional **Local mode** runs agents on your own machines, such as an NVIDIA DGX Spark, and never falls back to the cloud.

---

## 1. Requirements

| Tool | Version | Used for |
|---|---|---|
| Python | 3.11 or newer (tested on 3.12 and 3.14) | API server, agents, generated backends' checks |
| Node.js | 22 or newer (tested on 22 and 26) | dashboard, generated frontends' `tsc` / `vite build` |
| Git | any recent | checkpoints inside each build |
| A Nebius Token Factory API key | | model calls (https://tokenfactory.nebius.com) |
| Docker | optional | container sandbox for builds (otherwise builds run with the local runner) |

Works on Windows, macOS and Linux. The commands below use a POSIX shell (Git Bash on Windows); PowerShell equivalents are noted where they differ.

## 2. Get the code

```bash
git clone https://github.com/Naman123489/agentforge.git
cd agentforge
```

## 3. Python environment

```bash
python -m venv .venv
source .venv/bin/activate          # Windows Git Bash: source .venv/Scripts/activate
                                   # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pip install python-dotenv playwright
playwright install chromium        # headless browser for visual QA
```

`.[dev]` brings FastAPI, Uvicorn, pytest, ruff and bandit. These tools also check the apps the agents generate, so they must be installed in this same environment. `deploy/cloudrun/requirements.txt` has the exact pinned versions used in production.

## 4. Configure `.env`

```bash
cp .env.example .env
```

Open `.env` and set at least:

```ini
NEBIUS_API_KEY=your-nebius-key
AF_ROUTER_CONFIG=config/profiles/web-nemotron.toml
```

`.env` is git-ignored. Never commit it, and never put a provider key in frontend code.

**Model profiles** (`config/profiles/`):

| Profile | Use |
|---|---|
| `web-nemotron.toml` | **Recommended default.** Nemotron 3 Super for planning and review, Beam for code, Nemotron Nano for cheap tasks |
| `web-light.toml` | Lighter models, lowest cost |
| `web-quality.toml` | Stronger models where quality matters most |
| `spark-*.toml` | Models served on a DGX Spark (see `docs/DGX_SPARK_SETUP.md`) |

**Useful optional settings** (all documented in `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `AF_PLATFORM_TOKEN` | generated | Bearer token the dashboard must send (see step 6) |
| `AF_AUTH` | `on` | `off` disables the token check (local-only machines) |
| `AF_MAX_CONCURRENT_RUNS` | `2` | Builds allowed at the same time |
| `AF_RUN_COST_LIMIT_USD` | from profile | Hard cost cap per build |
| `AF_CREDIT_BALANCE_USD` | unset | Account-wide spend cap, tracked in `data/ledger.json` |
| `AF_REQUIRE_USER_KEY` | `0` | `1` = every user must bring their own Nebius key (public deployments) |
| `AF_SANDBOX` | `auto` | `local`, `docker`, or `auto` (Docker if its sandbox image exists) |
| `AF_DEPLOY_ENABLED` + `GITHUB_TOKEN` | off | Let the Deploy agent publish verified apps to GitHub |

## 5. Build the dashboard

```bash
cd web
npm install
npm run build        # writes web/dist, which the API serves at /
cd ..
```

## 6. Start AgentForge

```bash
python -m uvicorn server.app:app --port 8000
```

Open **http://localhost:8000**.

On first start without `AF_PLATFORM_TOKEN`, the server generates an access token, prints it in the terminal and saves it to `data/platform_token.txt`. In the dashboard, open **Settings → Platform access token**, paste it and save. Until you do, every API call returns **401 Unauthorized** and the dashboard shows "API not reachable".

Check that it is healthy:

```bash
curl http://localhost:8000/api/v1/health
```

`"sandbox": "degraded"` only means builds run with the local runner instead of a Docker container. That is normal on a developer machine.

### Dashboard development mode (hot reload)

Run the API as above, then in a second terminal:

```bash
cd web
npm run dev          # http://localhost:5173, proxies /api to http://localhost:8000
```

`npm run dev:demo` starts the dashboard with demo data and no API.

## 7. Your first build

1. Open **http://localhost:8000/new**. The bar at the top should say **Cloud mode · Nebius Token Factory**.
2. Describe an app, for example *"A recipe manager with sign-in, recipe CRUD and ingredient search"*.
3. Choose **Options → Low / Medium / High** effort, then **Build**.
4. Watch the timeline: plan and contract, backend and frontend in parallel, review, checkpoint. When the run is verified you can preview it and download the project.

A simple app typically takes 3 to 5 minutes and costs a few cents.

## 8. Run the tests

```bash
python -m pytest -q          # engine, server, security, database, MCP, local mode
cd web && npm test           # dashboard (Vitest)
cd web && npm run typecheck
```

## 9. Optional features

| Feature | How to turn it on | Docs |
|---|---|---|
| Deploy agent (publish to GitHub) | `AF_DEPLOY_ENABLED=1` and a fine-grained `GITHUB_TOKEN` (Administration + Contents read/write) | `docs/DEPLOY_AGENT.md` |
| Local mode (DGX Spark / local models) | `AF_LOCAL_MODE=1`, then run the execution service on the Spark | `docs/LOCAL_MODE.md`, `docs/DGX_SPARK_SETUP.md`, `docs/EXEC_SERVICE_SECURITY.md` |
| Security scans | Built in; also `python scripts/security_scan.py <project>` | `docs/UPGRADES_STATUS.md` |
| Databases (Supabase and others) | Dashboard → **Databases**, connect with your own project credentials | `docs/UPGRADES_STATUS.md` |
| MCP connectors | Dashboard → **MCP**: built-in catalogue and custom servers; nothing is authorized until you connect it | `docs/UPGRADES_STATUS.md` |
| Free cloud deploy of AgentForge itself | `Dockerfile` (Google Cloud Run) + `web/vercel.json` (dashboard on Vercel) | `docs/DEPLOY_FREE.md` |

## 10. Benchmarks

AgentForge was measured on 15 apps (easy, medium and hard). It verified 9 of 15, with all 9 passing an independent re-verification, at $0.144 per verified app. Six other models given the same apps in a single reply verified at most 6. Reports, charts and raw results are in `docs/benchmark/`; reproduce them with:

```bash
python scripts/bench_system.py --budget 7 --out bench_system_r2   # needs the API running and the platform token
python scripts/bench_system_report.py
python scripts/bench_oneshot.py --budget 10 && python scripts/bench_compare_report.py
```

## 11. Project layout

```
config/       model slots (models.toml) and router profiles
contracts/    the control-plane OpenAPI contract the dashboard is typed against
engine/       agents (planner, backend, frontend, reviewer, visual QA, security), router, prompts, DB, MCP, local mode
server/       FastAPI API: runs, pipeline, security, models, databases, MCP, tasks, local mode
web/          React 19 + Vite + Tailwind dashboard
exec_service/ execution service for Local mode (runs on the DGX Spark)
deploy/       Cloud Run requirements and DGX Spark scripts
scripts/      benchmarks, evals, security scan, Spark checks
tests/        pytest suites
docs/         design docs, setup guides, benchmark reports
data/         runtime state: runs, ledger, token (git-ignored)
```

## 12. Troubleshooting

| Symptom | Fix |
|---|---|
| Dashboard says "API not reachable"; console shows 401 | Paste `data/platform_token.txt` into **Settings → Platform access token** (step 6) |
| `/api/v1/health` shows `model_router: unavailable` | `NEBIUS_API_KEY` missing or wrong in `.env`; restart the server after editing |
| Frontend build fails on `vite build` with a Rollup native-module error | Delete the project's `frontend/node_modules` and rebuild; installs are serialized, but an interrupted install can leave it broken |
| Port 8000 already in use | `python -m uvicorn server.app:app --port 8001`, and set `AGENTFORGE_API_PROXY=http://localhost:8001` for `npm run dev` |
| Visual QA is skipped | `pip install playwright && playwright install chromium` |
| Run stops with a budget message | Raise `AF_RUN_COST_LIMIT_USD` / `AF_RUN_TOKEN_LIMIT`, or pick a higher effort |

## Security notes

- Provider keys (`NEBIUS_API_KEY`, `GITHUB_TOKEN`) stay on the server. A user's own key sent in `X-Model-Api-Key` lives only in that run's memory and is never written to disk.
- Keep `AF_AUTH=on` on any machine others can reach.
- Do not expose the Local-mode execution service to the internet; reach it through an SSH tunnel (`docs/EXEC_SERVICE_SECURITY.md`).
