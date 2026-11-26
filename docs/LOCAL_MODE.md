# Local mode: agents on your own machines (DGX Spark, workstation)

AgentForge runs in two modes that never mix:

| | Cloud mode (unchanged) | Local mode (new) |
|---|---|---|
| Models | Nebius Token Factory through the 3-slot router | Inference servers you run: NIM, vLLM, Ollama, any OpenAI-compatible server |
| Work | Contract-first pipeline (Planner → Backend ∥ Frontend → Reviewer) | Autonomous agent: plan, then a tool loop on a real workspace |
| Code runs on | The AgentForge server (Docker sandbox or process runner) | The **execution machine**, through `exec_service/` |
| Storage | `AGENTFORGE_CLOUD_ROOT` (default `data/`) | `AGENTFORGE_LOCAL_ROOT` (default `data-local/`) plus `AGENTFORGE_LOCAL_WORKSPACE` on the execution machine |
| API | `/api/v1/runs/**` | `/api/v1/local/**` |

There is no fallback between modes. If the local model or the execution machine is down, local requests fail
with `model_unavailable` or `exec_unreachable`. They never call a cloud model and never upload local files.
Local routes never read the `X-Model-Api-Key` header.

## 1. Start the execution service on the execution machine

On the DGX Spark, or on any Linux, macOS or Windows host that should run the agent's commands:

```bash
cd ~/agentforge && python3 -m venv .venv && .venv/bin/pip install -e ".[exec]"
deploy/spark/exec-service.sh            # or by hand:
AGENTFORGE_LOCAL_WORKSPACE=~/agentforge-ws .venv/bin/python -m exec_service   # 127.0.0.1:8765
```

On first start it writes a 256-bit token to `~/.agentforge-exec/token` (owner-only permissions). Copy that file to
the AgentForge machine with `scp`. Don't paste the token into chat, tickets or `.env.example`.

The service only listens on loopback. From the AgentForge machine, open a tunnel:

```bash
ssh -N -L 8765:127.0.0.1:8765 -L 8000:127.0.0.1:8000 <user>@<spark>
```

The tunnel forwards two ports: 8765 for the execution service and 8000 for the model server.

## 2. Configure the AgentForge server

```bash
AF_LOCAL_MODE=1
AGENTFORGE_EXEC_URL=http://127.0.0.1:8765          # the tunnel
AGENTFORGE_EXEC_TOKEN_FILE=/path/to/copied/token
AGENTFORGE_LOCAL_ENDPOINTS=http://127.0.0.1:8000   # optional; otherwise discovery scans local ports
# SPARK_HOST=<ip>                                  # alternative: adds http://<ip>:8000 and :8001
# AGENTFORGE_CLOUD_ROOT=..., AGENTFORGE_LOCAL_ROOT=...   # optional, must not overlap
```

Local mode stays off when `AF_REQUIRE_USER_KEY=1`, which marks a public deployment where users bring their own key.

For local development, `scripts/dev_local_server.py --port 8010 --exec-token-file <file> [--no-auth]` sets these
variables and starts the API.

## 3. Use it

In the dashboard, switch the sidebar to **Local**. The strip at the top always shows the mode, the model and the
machine that runs the work.

- **Local models.** Lists discovered endpoints and models. Context window, tool calling, streaming and JSON support
  come from the server. **Probe** sends small real requests and records the measured result with a timestamp.
  Anything not reported stays `unknown`. Chinese-origin models are listed but can't be selected (project rule).
- **Agent workspace.** Pick or create a workspace, give the agent a task, and optionally add a verification command.
  You can follow the plan, timeline, terminal output and tool activity live, approve or deny protected actions,
  and cancel at any time.

### What "completed" means
| Status | Meaning |
|---|---|
| `completed` | The agent called `finish(done)` **and** the verification command exited with 0 |
| `done_unverified` | The agent called `finish(done)` without a verification command; nothing proved the result |
| `failed` | The agent gave up, verification failed and wasn't fixed, a tool failed repeatedly, or the model or machine failed |
| `blocked` | The agent says it needs something it can't get (for example, an approval you denied) |
| `incomplete` | The step limit, time limit or token budget ran out, or the model stopped without calling `finish` |
| `cancelled` | You cancelled the session; the running command and any dev servers it started are killed |

## Components
- `engine/local/discovery.py`, `registry.py`, `probes.py`: server detection, the model registry, capability probes.
- `engine/models/`: the universal adapter (`OpenAICompatAdapter` for NIM, vLLM and OpenAI-compatible servers;
  `OllamaAdapter` for Ollama's native API). It covers chat, streaming, native or prompted tool calls, structured
  output, usage and classified errors.
- `engine/runtime/`: the agent loop (plan, act, observe, recover, verify), context compaction for small windows,
  limits, cancellation, the trace, and sessions.
- `engine/skills/` and `skills/*/SKILL.md`: model-independent skills, chosen by trigger words or by the user.
- `exec_service/`: the execution service (see `docs/EXEC_SERVICE_SECURITY.md`).
- `server/local_api.py`: the `/api/v1/local/*` routes.

## Not done yet
- **MCP servers.** These need a streaming-process endpoint on the execution service, so MCP servers run next to the
  files under the same approvals. Not implemented.
- **Container isolation per workspace.** The execution service jails file paths and holds dangerous commands for
  approval, but the shell itself is not sandboxed (see the security doc).
