# AgentForge Hybrid (Cloud + Local) — audit and implementation plan

Status: **approved 2026-11-03 and implemented**. Results: `docs/HYBRID_STATUS.md`. Audit date 2026-11-03.

---

## 0. Infrastructure facts found during the audit (measured, not assumed)

| Check | Result |
|---|---|
| DGX Spark reachable? | **No.** NVIDIA Sync `state-store.json` has `"devices": []`, `SPARK_HOST` is unset, `spark*.local` doesn't resolve, and the only other LAN host (192.168.29.85) refuses 22/80/8000/8001/11434. |
| Local inference on this PC | **Ollama 0.40.14 on `localhost:11434`** with one model, `qwen3.5:4b` (Q4_K_M, 262,144 ctx, capabilities `completion, vision, tools, thinking`). Qwen is Chinese-origin, so `is_banned_model()` already blocks it for production. It can only be a discovery or benchmark target. |
| Ports 8000/8001 (vLLM/NIM per `deploy/spark/serve.sh`) | Closed on localhost (no SSH tunnel open). |
| Git | `agentforge/` **is** a git repo (1 commit) with uncommitted changes from other sessions. I won't commit or stash. |
| Baseline tests | `pytest -q` before any change: 426 passed, 4 skipped. |

So acceptance test 2 (Nemotron Super on the Spark) is **blocked by infrastructure** until the Spark is paired or its address is given. Everything else can be built and tested for real on this machine, as long as there's a local model we're allowed to use (§12, decision 2).

---

## 1. Existing architecture

```
web/ (React 19 + Vite + Tailwind, react-query, SSE)
  └─ /api/v1/*  bearer token (data/platform_token.txt or AF_PLATFORM_TOKEN), optional X-Model-Api-Key (BYOK)
server/app.py        FastAPI Control Plane: runs CRUD, SSE events, files, preview, checkpoints, rollback, deploy
server/pipeline.py   Pipeline thread per run: Planner → contract → Backend ∥ Frontend → Reviewer → visual QA → checkpoint
server/state.py      RunRecord: run.json + events.jsonl under data/runs/<run_id>/, project in .../project (git)
engine/router/       ModelRouter: 3 slots A/B/C, policy (cost/quality/escalation), budget, health/circuit breaker,
                     retries, structured-output repair; AsyncOpenAI client against an OpenAI-compatible base_url
engine/planner|agents|reviewer   role agents; Reviewer verdict is deterministic (checks, not model opinion)
extras/sandbox.py    Docker (no network, limits) or scrubbed-env process runner for generated code
config/models.toml + config/profiles/*.toml   slot → model mapping; spark-* profiles point slots at ${SPARK_HOST}
deploy/spark/*.sh    vLLM container recipes for the Spark (never run on a Spark yet)
```

What the pipeline is: a **fixed, contract-first build pipeline** (plan → generate whole files → check → repair). It is not an autonomous tool-using agent. Agents never run arbitrary commands, and the model never sees a terminal.

## 2. Map of the current cloud implementation (must stay byte-for-byte compatible)

| Concern | Where | Notes |
|---|---|---|
| Provider | `config/models.toml [provider]`, `engine/router/router.py::_make_client` | Nebius Token Factory, `NEBIUS_API_KEY` or a per-run BYOK key |
| Model choice | `AF_ROUTER_CONFIG=config/profiles/web-nemotron.toml` (.env default) | A = Super, B = Beam, C = Nano |
| Run storage | `data/runs/<id>/{run.json,events.jsonl,project/}` | `create_app(data_dir=...)` defaults to `ROOT/data/runs` |
| Spend ledger | `data/ledger.json` | AccountLedger |
| Auth token | `data/platform_token.txt` | server-wide, not per mode |
| Benchmarks | `data/bench_*`, `docs/benchmark/` | **not touched** |
| API | `/api/v1/health, /models, /runs/**` | 25 endpoints, OpenAPI in `contracts/` |

## 3. Proposed local architecture

```
                         ┌──────────────── AgentForge host (this PC or any machine) ───────────────┐
 browser ── /api/v1 ───► │ server/app.py                                                           │
                         │   ├─ cloud: unchanged Pipeline + ModelRouter → Nebius                   │
                         │   └─ /api/v1/local/* (new router, disabled unless AF_LOCAL_MODE=1)       │
                         │        ├─ engine/local/registry  endpoints + discovered models           │
                         │        ├─ engine/models/adapter  universal ModelAdapter                  │
                         │        ├─ engine/runtime         autonomous agent loop + trace           │
                         │        └─ engine/local/exec_client ──HTTPS/SSH tunnel──┐                 │
                         │   storage: AGENTFORGE_CLOUD_ROOT | AGENTFORGE_LOCAL_ROOT (disjoint)       │
                         └────────────────────────────────────────────────────────┼─────────────────┘
                                                                                  ▼
                         ┌──────────── DGX Spark (or any execution machine) ──────────────┐
                         │ exec_service/ (standalone FastAPI, bound to 127.0.0.1)          │
                         │   fs · terminal · processes/dev servers · git · tests           │
                         │   bearer auth · workspace jail · approvals · timeouts · audit   │
                         │   AGENTFORGE_LOCAL_WORKSPACE = /home/<user>/agentforge-ws       │
                         │ inference: vLLM / NIM / Ollama (Nemotron Super) on :8000 etc.   │
                         └─────────────────────────────────────────────────────────────────┘
```

Key rules this design enforces:

- **Mode is explicit on every request.** Local endpoints live under `/api/v1/local/*`, and cloud stays at `/api/v1/runs`. No code path picks a cloud model for a local session. If the local model is down, the session fails with `model_unavailable`. There is no fallback to cloud.
- **Local files never leave local infrastructure.** The local runtime only talks to registered local endpoints and the exec service. Registering a public-internet endpoint as "local" is rejected unless the user explicitly marks it trusted (§9).
- **The runtime is model-agnostic.** Nemotron specifics such as `chat_template_kwargs` live only in endpoint or model profile data, never in `engine/runtime`.

### 3.1 Local model discovery (Phase 2–3)
For each registered endpoint, probes run in order, and the first that answers identifies the server type:

| Server | Health | Models | Metadata read |
|---|---|---|---|
| NIM | `GET /v1/health/ready` | `GET /v1/models` | `GET /v1/metadata` (model info, version) |
| vLLM | `GET /health`, `GET /version` | `GET /v1/models` | `max_model_len` per model |
| Ollama | `GET /api/version` | `GET /api/tags` | `POST /api/show`: `context_length`, `capabilities` (`tools`, `thinking`, `vision`) |
| OpenAI-compatible | — | `GET /v1/models` | whatever the payload carries |

Every capability is a tri-state: `yes | no | unknown`, with a `source` (`declared_by_server`, `probe:<timestamp>`, `user`). "Probe" is an explicit button or API call that sends a real tiny request (a tool-call round-trip, a streaming request, a JSON request) and records the result. Nothing is inferred from the model name. Discovery runs at server startup (non-blocking, with a timeout) and on `POST /local/discover`. Users can add or remove custom endpoints. The Chinese-origin rule reuses `is_banned_model()`, so such models are listed but marked `allowed: false`.

### 3.2 Universal model adapter (Phase 4)
`engine/models/adapter.py`:
```python
class ModelAdapter(Protocol):
    async def chat(self, messages, *, tools=None, response_schema=None, max_tokens=None, timeout_s=None) -> ChatResult
    def stream(self, messages, **same) -> AsyncIterator[ChatDelta]
    async def health(self) -> HealthStatus
# ChatResult: text, tool_calls[list[ToolCall]], usage{in,out,reasoning|None}, finish_reason, raw_model, latency_s
# Errors: one typed hierarchy reusing engine.router.health.ErrorKind + ContextOverflow, ServerDown, Timeout
```
- `OpenAICompatAdapter` covers NIM, vLLM, Ollama `/v1` and generic servers through the existing `openai` SDK.
- **Tool-calling fallback:** if the model's `tool_calling` is `no` (or a native call returns malformed calls), the adapter switches to prompted tool calling. Tool schemas go in the system prompt, the model answers with a fenced `tool_call` JSON block, and a strict parser validates it against the schema. The trace records which mode was used.
- Structured output uses `response_format` json_schema when it's probed as supported. Otherwise the adapter uses prompt plus validate plus one repair, the same pattern as the router.
- The cloud `ModelRouter` is **not** rewritten. It keeps its policy engine. It can be wrapped later if you want the runtime available in cloud mode, but that's not part of this plan.

### 3.3 Autonomous agent runtime (Phase 6, core)
`engine/runtime/{loop,trace,context,tools}.py`:
1. **Plan.** The model writes a short numbered plan (stored and shown). It can revise it later with `update_plan`.
2. **Loop** up to `max_iterations`: model call → zero or more tool calls → execute them through the exec service → feed back observations (truncated with a pointer to the full output). Each step emits trace events (`thought`, `tool_call`, `tool_result`, `error`, `plan_updated`).
3. **Recover.** Tool errors come back as structured observations (`exit_code`, `stderr` tail, `error_kind`). Repeating the same failing call 3 times triggers a forced "change approach" message. A transient model error is retried with backoff. On context overflow the runtime compacts the history (older tool output becomes summaries) and retries once, then fails honestly.
4. **Verify.** The task ends only when the model calls `finish(status, summary, verification_command?)`. If a verification command is given or configured (for example `pytest -q`), the runtime runs it itself. **The final status comes from evidence:** `completed` only if `finish` was called and the last verification passed. Otherwise the status is `failed`, `incomplete` (iteration or time limit), `cancelled` or `blocked_on_approval`.
5. **Limits:** max iterations, wall-clock timeout, per-tool timeout, token budget, and output-size caps.
6. **Cancel:** `DELETE /local/sessions/{id}` cancels the asyncio task and kills the running exec process through the service.
7. **Trace** is persisted to `LOCAL_ROOT/sessions/<id>/trace.jsonl` and streamed over SSE using the same event-ID scheme as runs.

### 3.4 Execution service (Phase 5, 7, 8) — `exec_service/` (separately deployable)
| Endpoint | Purpose |
|---|---|
| `GET /v1/health` | version, machine name, OS, workspace root, free disk |
| `GET/POST /v1/workspaces` | list or create project dirs under `AGENTFORGE_LOCAL_WORKSPACE` |
| `GET /v1/ws/{ws}/tree`, `GET .../file`, `PUT .../file`, `POST .../edit` (multi-edit, exact-match), `POST .../search`, `POST .../move`, `DELETE .../file` (approval) | filesystem |
| `POST /v1/ws/{ws}/exec` | run argv or a shell string in cwd ⊂ workspace, with timeout, scrubbed env, output caps |
| `POST /v1/ws/{ws}/processes`, `GET .../processes/{pid}/logs`, `DELETE .../processes/{pid}` | dev servers and long jobs |
| `GET /v1/approvals`, `POST /v1/approvals/{id}` | approve or deny destructive actions |
| `POST /v1/cancel/{exec_id}` | kill a running command |

Git, package managers and tests run through `exec`, wrapped as typed tools on the runtime side (`git_status`, `git_diff`, `git_commit`, `install_deps`, `run_tests`, `start_dev_server`, `http_check`). The service runs on Linux (the Spark) and on Windows, so the same binary can be tested on this PC.

### 3.5 Skills and MCP (Phase 9)
- `skills/<name>/SKILL.md` contains frontmatter (`name`, `description`, `triggers`, `tools`) plus model-agnostic instructions. The initial set: software-dev, frontend, backend, python, debugging, database, git, testing, architecture, docs, research. Skills are selected by trigger match or picked by the user, then injected into the system prompt. Which skills were used is recorded in the trace.
- MCP: a client for **stdio** MCP servers configured in `LOCAL_ROOT/mcp.json`. Their tools appear as `mcp__<server>__<tool>`. An MCP server is launched **through the exec service on the execution machine**, so local files stay local. A tool call to an MCP server needs the same approval treatment as `exec`. This adds the optional `mcp` Python package.

### 3.6 Capability profiles
`LOCAL_ROOT/models/<endpoint>/<model>.json` holds the discovered fields, probe results with timestamps, and `benchmarks: []`. Benchmarks are only filled by a real run of `scripts/bench_local.py`, and the UI shows "not benchmarked" otherwise.

### 3.7 UI (Phase 10), same design language (nv-* tokens, Panel, Badge, Tabs)
- **TopBar mode switch** (Cloud | Local) plus a persistent **context strip**: `mode · model · execution machine`. In local mode the switch is disabled (with an explanation) when `AF_LOCAL_MODE` is off.
- **/local/models** (local model manager): endpoints list, add or remove custom endpoints, refresh, per-model capabilities (tri-state badges), "Probe" button, and server-down state.
- **/local/workspace** (agent workspace): project selector, chat, file explorer (from the exec service), execution timeline (trace), terminal output pane (plain `<pre>`, streamed), tool activity, approval prompts, and a Cancel button.
- Cloud pages are unchanged. The run list shows only cloud runs, and the local workspace shows only local sessions.

## 4. New and modified files

**New**
```
engine/storage.py                      StorageRoots (env-driven), mode guard helpers
engine/local/{__init__,registry,discovery,probes,capabilities,exec_client}.py
engine/models/{__init__,adapter,openai_compat,toolcall_fallback,errors}.py
engine/runtime/{__init__,loop,trace,context,tools,session}.py
engine/skills/{__init__,loader}.py     + skills/*/SKILL.md (11)
engine/mcp/{__init__,client}.py        (Phase 9, optional dep)
server/local_api.py                    APIRouter mounted at /api/v1/local
exec_service/{__init__,app,config,fs,proc,policy,audit,secrets}.py, exec_service/requirements.txt, exec_service/README.md
deploy/spark/exec-service.sh           install and run on the Spark (systemd user unit, 127.0.0.1)
scripts/local_smoke.py, scripts/bench_local.py
tests/local/test_storage.py, test_discovery.py (against a real in-process fake HTTP server AND, when present, the real Ollama),
  test_adapter.py, test_exec_service.py (real subprocesses, real files in tmp), test_exec_security.py,
  test_runtime.py, test_local_api.py, test_mode_isolation.py
web/src/pages/LocalModelsPage.tsx, LocalWorkspacePage.tsx
web/src/components/local/{ModeSwitch,ContextStrip,EndpointList,ModelCard,FileTree,Timeline,TerminalPane,ApprovalDialog,ChatPane}.tsx
web/src/api/local.ts, web/src/state/mode.ts
docs/LOCAL_MODE.md, docs/EXEC_SERVICE_SECURITY.md
```
**Modified (additive only)**
```
server/app.py      data_dir default via StorageRoots; mount local router when AF_LOCAL_MODE=1; health adds "local" dep
server/state.py    RunRecord.mode = "cloud" (defaulted when absent in old run.json)
.env.example       new variables, no values
.gitignore         local root default dir
web/src/App.tsx, components/shell/TopBar.tsx, AppShell.tsx (nav entries), api/endpoints.ts
contracts/agentforge-openapi.yaml   /local/* paths (additive)
pyproject.toml     optional extras: [local] (none required beyond existing), [exec] fastapi+uvicorn, [mcp] mcp
```

## 5. Dependency changes
- **Python core:** none new. `httpx`, `openai` and `pydantic` are already present.
- **`[exec]` extra** for the execution machine: `fastapi`, `uvicorn` (already dev deps here).
- **`[mcp]` extra:** `mcp` (official Python SDK). This is optional, and the MCP features hide when it's absent.
- **Web:** none planned. The terminal pane is a streamed `<pre>`, and the file tree is a custom component.

## 6. API contracts (new; all under bearer auth)
```
GET    /api/v1/local/status                 {enabled, roots:{local}, exec:{url,reachable,machine}, endpoints:n}
GET    /api/v1/local/endpoints              [{id,url,kind:nim|vllm|ollama|openai|unknown,status,last_checked,error}]
POST   /api/v1/local/endpoints              {url, name?, api_key_env?, trusted_remote?} -> endpoint (probed)
DELETE /api/v1/local/endpoints/{id}
POST   /api/v1/local/discover               re-probe all; returns endpoints+models
GET    /api/v1/local/models                 [{id,endpoint_id,name,context_window|null,tool_calling,streaming,
                                              json_schema:{value:yes|no|unknown,source}, allowed, blocked_reason}]
POST   /api/v1/local/models/{id}/probe      runs real capability probes, returns updated profile
GET    /api/v1/local/workspaces             (proxy to exec service)          POST same {name}
GET    /api/v1/local/workspaces/{ws}/tree   GET .../file?path=
POST   /api/v1/local/sessions               {workspace, model_id, goal, skills?, limits?} -> 202 session
GET    /api/v1/local/sessions               GET /{id}   GET /{id}/events (SSE)   DELETE /{id} (cancel)
POST   /api/v1/local/sessions/{id}/messages {text}  (follow-up turn in the same session)
POST   /api/v1/local/approvals/{id}         {decision: approve|deny}
```
Errors use the existing `{error, message, request_id}` shape. New codes: `local_mode_disabled`, `model_unavailable`, `exec_unreachable`, `approval_required`, `context_overflow`, `path_outside_workspace`.
Execution service contract: §3.4, authenticated with `Authorization: Bearer <exec token>`.

## 7. Storage changes
| Variable | Default (computed, overridable) | Holds |
|---|---|---|
| `AGENTFORGE_CLOUD_ROOT` | `<repo>/data` (**today's location, so no migration**) | `runs/`, `ledger.json` |
| `AGENTFORGE_LOCAL_ROOT` | `<repo>/data-local` | `endpoints.json`, `models/`, `sessions/<id>/{session.json,trace.jsonl}`, `mcp.json` |
| `AGENTFORGE_LOCAL_WORKSPACE` | set on the **execution machine** (the exec service refuses to start without it) | project directories the agent edits |

- At startup, `StorageRoots.validate()` refuses roots that are equal or nested in either direction.
- The platform token stays where it is (it is server-wide).
- `RunRecord` gets a `mode` field. Old `run.json` files load as `cloud`.
- There is no API that moves or copies between modes. Follow-up and rollback endpoints reject a cross-mode ID.

## 8. Migration strategy
- Cloud root defaults to the current `data/`, so existing runs, history, ledger and benchmarks stay in place, unmoved. `data/bench_*` and `docs/benchmark/` are never opened for writing.
- Every phase is additive, and `AF_LOCAL_MODE` defaults to **off**. With it off, the server behaves exactly as today (verified by the existing suite and a cloud live smoke after each phase).
- Local mode is **forced off** when `AF_REQUIRE_USER_KEY=1` (public BYOK deployment), so a public cloud host can never be pointed at someone's LAN.

## 9. Security considerations
**Execution service (runs model-written commands; treat all input as hostile):**
- Binds to `127.0.0.1` by default, and AgentForge reaches it through an SSH tunnel. Binding to another interface requires `--host` plus `EXEC_ALLOW_LAN=1`. It refuses to bind `0.0.0.0` unless it gets an explicit flag. It is not meant for the internet.
- It uses a 256-bit bearer token generated on first start and written with 0600 permissions. The token is never logged, never returned by any endpoint, and never placed in `.env.example` or browser code. AgentForge reads it from a file path (`AGENTFORGE_EXEC_TOKEN_FILE`).
- **Workspace jail:** every path is resolved (`realpath`, symlinks followed) and must be `is_relative_to(workspace)`. Absolute paths, `..`, NUL characters, Windows drive and UNC prefixes, device names, and symlinks pointing outside the workspace are all rejected. `cwd` gets the same treatment.
- **Approvals:** a policy classifies commands and file operations. Destructive ones (`rm -r`, `del /s`, `git reset --hard`, `git clean`, `git push --force`, any `git push`, `sudo`, `chmod -R`, `dd`, `mkfs`, `curl|sh`, package uninstall, deleting files, writing outside the source tree such as `.git/`) return `409 approval_required` with an approval ID. Nothing runs until a user approves it in the UI. Approval is per action and expires.
- Commands get timeouts (default and maximum), output caps, process-group kill on timeout or cancel, and a concurrency limit.
- Each command runs with a scrubbed environment containing only `PATH`, `HOME`, `LANG` and the like. Service secrets never reach child processes, and known secret patterns are redacted from returned output and logs.
- An append-only JSONL **audit log** records every request (who, what, decision, exit code, duration) on the execution machine.
- Honest limitation: on its own this is not a container sandbox, and network egress by commands isn't blocked. A Docker-per-workspace mode can be added later on the Spark, where Docker exists.

**AgentForge server:**
- Local endpoints are user-entered URLs, which is an SSRF risk. They are allowed only with local mode on and auth required. Private and loopback addresses are accepted. A public address needs `trusted_remote: true`, plus a warning that prompts and file contents will be sent there.
- Local endpoint API keys (if any) are referenced by env var name, the same as cloud.
- The local API never accepts or forwards `X-Model-Api-Key` (the Nebius key), so cloud credentials never reach local servers.

## 10. Phases and their tests
| # | Phase | Proof it works (real, not simulated) |
|---|---|---|
| 1 | Storage separation | tests: disjoint roots, old run.json → cloud, cross-mode rejection; full existing suite green |
| 2 | Local inference connectivity | adapter-level call to the real Ollama here; Spark reported blocked |
| 3 | Discovery and registry | discovery against real Ollama (finds `qwen3.5:4b`, flags it banned) plus an in-process vLLM-shaped and NIM-shaped HTTP server for those parsers |
| 4 | Adapter | chat, stream, native tools, fallback tools, overflow/down/timeout errors against a real local server |
| 5 | Exec service | real subprocesses and files in temp dirs, traversal attack suite, approval flow, timeout kill, auth |
| 6 | Runtime | loop with a real local model plus a deterministic scripted adapter (for unit tests only, labelled as such) |
| 7 | FS/terminal tools | runtime ↔ exec service end to end |
| 8 | Dev workflows | install deps, start dev server, http check, run tests, fix a seeded bug |
| 9 | Skills/MCP | loader tests; MCP against a real stdio MCP server |
| 10 | UI and tests | vitest, tsc, eslint; browser check in the preview pane; final acceptance report |

## 11. Acceptance tests: expected status given current infrastructure
| # | Test | Expected |
|---|---|---|
| 1 | Cloud talks to Nebius | testable (live smoke, costs a few cents) |
| 2 | Local talks to Nemotron Super on the Spark | **blocked:** Spark unreachable |
| 3 | Discovery finds other models | testable (Ollama on this PC) |
| 4 | Switching modes doesn't mix storage | testable |
| 5–12 | inspect, create and multi-edit files, authorized commands, deps, dev server, bug fix, tests with real results, recovery, cancel | testable with the exec service on this PC **and an allowed local model** (decision 2) |
| 13 | Local works without cloud | testable (run with `NEBIUS_API_KEY` unset) |
| 14/15 | Cloud still works | testable |

## 12. Decisions needed from you
1. **Approve this plan** (or amend it).
2. **Which local model should the acceptance tests use while the Spark is unreachable?** The only local model is `qwen3.5:4b` (Chinese-origin, so benchmarks-only under your rule). Options:
   a. Pull an NVIDIA model into Ollama on this PC for testing, for example `nemotron-mini` (~2.7 GB). A 4B model may be too weak to finish the multi-step tasks; any such result will be reported honestly.
   b. Allow `qwen3.5:4b` for **local tests only** (never selectable as a production model).
   c. Pair the Spark (NVIDIA Sync, or give me its IP plus an SSH tunnel), which also unblocks test 2.
3. Confirm the default `AGENTFORGE_LOCAL_ROOT=<repo>/data-local`, or name another path or drive.
