# Hybrid Cloud + Local: implementation status and acceptance results (2026-11-03)

Plan: `docs/HYBRID_LOCAL_PLAN.md` (approved). User docs: `docs/LOCAL_MODE.md`. Security: `docs/EXEC_SERVICE_SECURITY.md`.

## Test environment (measured)
- **DGX Spark: not reachable from this PC.** NVIDIA Sync has no paired device, `SPARK_HOST` is unset, and nothing
  answered on the LAN. Every "local" result below ran on **this Windows PC**: Ollama 0.40.14 with
  `nemotron-mini:latest` (NVIDIA, 4.2B, Q4_K_M, **4,096-token context**), pulled with your approval, plus the
  execution service on `127.0.0.1:8765`.
- `qwen3.5:4b` was discovered and correctly **blocked** (Chinese-origin, benchmarks only).

## Phases
| # | Phase | State | Evidence |
|---|---|---|---|
| 1 | Storage separation | done | `engine/storage.py`; cloud root = existing `data/` (nothing moved); `tests/local/test_local_api.py` storage tests |
| 2 | Local inference connectivity | done (this PC); **Spark blocked** | live chat and stream against Ollama, `tests/local/test_live_local.py` |
| 3 | Discovery and registry | done | real Ollama discovery; NIM, vLLM and OpenAI shapes in `test_discovery_adapter.py` (replayed responses, since no such server runs here) |
| 4 | Universal adapter | done | `engine/models/`: native and prompted tools, swallowed-call detection, argument-envelope unwrapping, context pre-check, error classes |
| 5 | Execution service | done | `exec_service/`, 22 tests with real files and processes (1 skipped: symlink creation needs admin rights on Windows) |
| 6 | Agent runtime | done | `engine/runtime/`, 17 deterministic tests (scripted model, real execution) plus live runs |
| 7 | Filesystem and terminal tools | done | list, read, write, multi-edit, search, run, background processes, http_get |
| 8 | Dev workflows | done (mechanics) | dev server plus HTTP check, install and test commands, approvals for git push/reset |
| 9 | Skills / MCP | **skills done, MCP not implemented** | 11 skills in `skills/`; MCP needs a streaming-process endpoint (follow-up) |
| 10 | UI and tests | done | Cloud/Local switch, context strip, Local models page, Agent workspace; 48 vitest tests; checked in the browser |

## Acceptance tests
"Mechanics" means a scripted model drives the real execution service, so the control flow is proven
deterministically. "Live" means `nemotron-mini` drove it.

| # | Test | Result |
|---|---|---|
| 1 | Cloud talks to Nebius | **PASS (live).** `scripts/live_smoke.py`: slot C Nano, B Beam and A Super all answered (~$0.0004). The script then crashed printing a Unicode character to the Windows console (an existing bug) |
| 2 | Local talks to Nemotron Super on the Spark | **BLOCKED: Spark unreachable** |
| 3 | Discovery finds other models | **PASS (live).** Found `nemotron-mini` and `qwen3.5:4b` with real context and capability metadata; Qwen blocked |
| 4 | Switching modes doesn't mix storage | **PASS.** Tests, plus the real roots: sessions only under `data-local/sessions`, no cloud `run.json` or `events.jsonl` references them |
| 5 | Agent inspects a project | **PASS (live) for tool use; the model's summary was wrong.** It listed and read files for real, then made up function names; the runtime reported `done_unverified`, not completed |
| 6 | Creates files | **PASS (live) for the action, FAIL for quality.** It created `hello.py` through the UI but wrote plain text, not Python; verification failed, so the result was `failed` |
| 7 | Multi-edits files | PASS (mechanics); not shown live |
| 8 | Runs authorized commands | PASS (live): ran `python -m pytest`; protected commands held for approval (mechanics, approve and deny) |
| 9 | Installs dependencies / dev server | PASS (mechanics: background process plus `http_get` against a real HTTP server). Live: the model did not think to `pip install pytest` |
| 10 | Fixes a demonstrated bug | **FAIL (live)** with nemotron-mini: it found `a + b` but sent wrong edit arguments, then looped. PASS (mechanics) |
| 11 | Runs tests and reports real results | PASS: verification runs the command itself; exit code and output are recorded; `completed` only when it exits 0 |
| 12 | Recovers from a failed tool | PASS (mechanics and live): errors are fed back with the argument schema, and repeated-failure detection fired live |
| 13 | Cancels | PASS: kills the running process tree and stops the session's dev servers (tests, plus the UI Cancel button) |
| 14 | Local works without cloud | **PASS (live):** session ran with `NEBIUS_API_KEY` removed from the environment |
| 15 | Cloud still works | **PASS:** full existing suite plus the live smoke (#1) |

**Bottom line:** the platform side (separation, discovery, adapter, execution service, runtime, UI) works and
tells the truth about outcomes. Real autonomous coding needs a stronger local model than a 4B model with 4k context.
Nemotron 3 Super on the Spark (blocked) is the intended target.

## Bugs found and fixed during live testing
- Ollama 0.40 + nemotron-mini returns blank content when a native tool call fails to parse. The adapter now detects
  this and switches to prompted tool calls.
- nemotron-mini wraps arguments in an extra `{type, functionName, arguments}` envelope. The adapter unwraps it.
- Windows `cmd /c` mangled quoted paths with spaces. The command is now passed as a `/s /c "..."` string.
- The 2,048-token reply reservation overflowed a 4k window. The reply budget is now sized from the remaining context.
- Cancellation could miss a command whose process hadn't spawned yet. Early cancels are now remembered.

## Follow-ups
1. Pair the Spark (or give its IP plus an SSH tunnel), serve Nemotron Super (`deploy/spark/serve.sh super`), install
   the execution service there (`deploy/spark/exec-service.sh install`), and rerun acceptance tests 2 and 5–10 live.
2. MCP: a streaming-process endpoint on the execution service, plus an MCP stdio client.
3. Optional Docker-per-workspace isolation on the Spark.

## Spec compliance, point by point (updated 2026-11-03, after the Spark-readiness pass)
Legend: ✅ done and tested · 🟡 partial · ❌ not done · ⛔ blocked by infrastructure

| Spec point | Status | Notes |
|---|---|---|
| Cloud mode unchanged (Nebius, models, agents, storage, history) | ✅ | Existing suite passes; live Nebius smoke passed |
| Local mode connects to local inference servers | ✅ | Ollama tested live; vLLM/NIM covered by replayed responses |
| Primarily the DGX Spark running Nemotron Super | ⛔ | Code paths ready (`SPARK_HOST`, `:8000` Super, request options, `scripts/spark_check.py`); never run against a Spark |
| Don't assume Ollama; discover the real server | ✅ | Detection order: Ollama, NIM, vLLM, generic OpenAI |
| Separate storage roots via env vars, no hardcoded paths | ✅ | `AGENTFORGE_CLOUD_ROOT`, `AGENTFORGE_LOCAL_ROOT`, `AGENTFORGE_LOCAL_WORKSPACE`; nested or equal roots refused |
| Never move projects between modes / no silent fallback / never upload local files | ✅ | No such code path exists; tested (model down → 503, not cloud) |
| Discovery: health, models, metadata, context, tool calling, streaming; "unknown" when not reported | ✅ | Tri-state with source; probes measure; nothing inferred from names |
| Discovery at startup and on refresh; custom endpoints | ✅ | Plus `SPARK_HOST` / `AGENTFORGE_LOCAL_ENDPOINTS`, now registered even when other endpoints exist |
| Universal adapter: chat, streaming, tools, structured output, usage, health, errors | ✅ | `engine/models/` |
| Tool-calling fallback for models without native tools | ✅ | Fenced, tag and bare `tool_call:` forms; swallowed native calls detected |
| Runtime: plan → tool loop (observe, recover, verify), trace, iteration limits, timeouts, cancel | ✅ | `engine/runtime/`; "completed" needs a passing verification |
| No Nemotron-specific logic in the runtime | ✅ | Model specifics live only in endpoint options (`extra_body`) |
| Execution service: filesystem, terminal, git, package managers, dev servers, tests | ✅ | Typed git tools added; package managers and tests through `run_command` |
| Execution service: auth, validation, workspace jail, traversal protection, approvals, timeouts, logs, secrets, not public | ✅ | See `docs/EXEC_SERVICE_SECURITY.md`; the shell is not containerised (documented limitation) |
| AgentForge may run on a different machine | ✅ | HTTP + token over an SSH tunnel |
| Execution service tested on Linux (the Spark's OS) | 🟡 | POSIX code paths (`/bin/sh`, process groups) written but only run on Windows; Docker Desktop is stopped here |
| Model-independent skills (11 areas) | ✅ | `skills/*/SKILL.md` |
| MCP support | ❌ | Needs a streaming-process endpoint on the execution service |
| Capability profiles without unearned benchmark claims | ✅ | `benchmarks: []` until a real run; UI shows "not run" |
| UI: Cloud/Local selector, local model manager, agent workspace (chat, project, files, timeline, terminal, tools, cancel) | ✅ | Checked in the browser |
| UI always shows active mode, model and execution machine | ✅ | Context strip on every page |
| UI live token streaming of the model's reply | 🟡 | The trace updates per step (plan, tool call, result); reply text is not streamed token by token |
| Error handling: server down, context overflow, tool failure, DGX disconnect, timeout; never report a failure as completed | ✅ | Tested; seen live (overflow, verification failure) |
| Acceptance tests (15) | 🟡 | See the table above: 2 blocked by the Spark; 5, 6 and 10 fail live with the 4B model |
| No simulated terminal, filesystem or discovery | ✅ | The product has none. Unit tests use a labelled scripted model and replayed NIM/vLLM responses; the files, commands and Ollama are real |
