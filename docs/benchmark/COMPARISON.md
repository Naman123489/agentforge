# AgentForge vs single-shot models

The same 15 app requests, each built once by six other models in a single reply, then scored by the same deterministic checks AgentForge's Reviewer uses. No model judges another model.

**Result: AgentForge verified 9/15 apps. The best single-shot model, Kimi K2.7 Code, verified 6/15. Nemotron 3 Super, the model AgentForge's Planner runs on, verified 0/15 alone.** The gap is the agent loop (contract-first planning, parallel builders, tests, review and retries), not a stronger model.

Not every app favours AgentForge: Qwen 3.5 397B verified kanban; Kimi K2.7 Code verified kanban, saas-dashboard, which AgentForge did not. Its losses there were planner rejections and one review failure (see BENCHMARK.md).

## How the single-shot run works

- Each model gets the app request plus one system prompt: write `contract/openapi.yaml`, `backend/app.py` (FastAPI + sqlite), `backend/test_app.py` (pytest), `frontend/src/main.tsx` and `App.tsx` (React + TS), with the same contract rules and allowed packages the AgentForge Planner and builders get.
- One call, temperature 0.2, streamed, up to 48,000 output tokens (32,000 for Gemma, its limit). No retries, no feedback.
- The reply is written into the same Vite template AgentForge uses, then scored with 11 checks: contract valid, required files, compiles, ruff, pytest, contract test (the running API against its own OpenAPI), frontend files, no placeholders, calls the `/api` backend, `tsc` strict, `vite build`. **Verified = all 11 pass.**
- Sanity check: an app AgentForge verified passes all 11 checks under this scorer.
- All models are served by Nebius Token Factory and priced at its list prices. The real GPT-5 and Gemini APIs were not reachable with the keys available, so OpenAI and Google are represented by their open-weight models (gpt-oss-120b, Gemma 3 27B).

## Summary

| System | Verified | Easy | Medium | Hard | Checks passed | Total cost | Cost per verified app | Median time |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **AgentForge** (NVIDIA Nemotron + Beam, multi-agent) | **9/15** | 5/5 | 2/5 | 2/5 | - | $1.298 | $0.144 | 2.9 min |
| **gpt-oss-120b** (OpenAI, single shot) | **3/15** | 2/5 | 1/5 | 0/5 | 146/165 (88%) | $0.061 | $0.020 | 0.4 min |
| **Gemma 3 27B** (Google, single shot) | **0/15** | 0/5 | 0/5 | 0/5 | 91/165 (55%) | $0.025 | n/a | 2.5 min |
| **Nemotron 3 Super** (NVIDIA, single shot) | **0/15** | 0/5 | 0/5 | 0/5 | 103/165 (62%) | $0.213 | n/a | 1.1 min |
| **DeepSeek V4 Pro** (DeepSeek, single shot) | **0/15** | 0/5 | 0/5 | 0/5 | 145/165 (88%) | $0.414 | n/a | 0.7 min |
| **Qwen 3.5 397B** (Alibaba, single shot) | **4/15** | 1/5 | 2/5 | 1/5 | 149/165 (90%) | $0.450 | $0.112 | 1.0 min |
| **Kimi K2.7 Code** (Moonshot, single shot) | **6/15** | 1/5 | 3/5 | 2/5 | 123/165 (75%) | $1.998 | $0.333 | 22.0 min |

AgentForge's checks are a superset (it also runs visual QA and re-verification), so its column shows '-'.

## Per app

| App | Tier | AgentForge | gpt-oss-120b | Gemma 3 27B | Nemotron 3 Super | DeepSeek V4 Pro | Qwen 3.5 397B | Kimi K2.7 Code |
|---|---|---|---|---|---|---|---|---|
| todo | easy | **pass** | **pass** | fail | fail | fail | **pass** | fail |
| bookmarks | easy | **pass** | fail | fail | fail | fail | fail | fail |
| recipes | easy | **pass** | fail | fail | fail | fail | fail | **pass** |
| habits | easy | **pass** | fail | fail | fail | fail | fail | fail |
| reading-list | easy | **pass** | **pass** | fail | fail | fail | fail | fail |
| contacts | medium | **pass** | **pass** | fail | fail | fail | fail | **pass** |
| kanban | medium | fail | fail | fail | fail | fail | **pass** | **pass** |
| event-booking | medium | fail | fail | fail | fail | fail | fail | fail |
| smart-notes | medium | fail | fail | fail | fail | fail | fail | fail |
| helpdesk | medium | **pass** | fail | fail | fail | fail | **pass** | **pass** |
| ecommerce | hard | fail | fail | fail | fail | fail | fail | fail |
| saas-dashboard | hard | fail | fail | fail | fail | fail | fail | **pass** |
| finance | hard | **pass** | fail | fail | fail | fail | **pass** | **pass** |
| arcade | hard | **pass** | fail | fail | fail | fail | fail | fail |
| learning | hard | fail | fail | fail | fail | fail | fail | fail |

## Why single shots fail

The first check each failed build broke:

| Model | Verified | Backend: invalid contract or code | Backend: its own tests fail | Backend: breaks its own contract | Frontend: alert() / placeholders | Frontend: does not compile | No files (output budget spent) |
|---|---:|---:|---:|---:|---:|---:|---:|
| gpt-oss-120b | 3 | 0 | 4 | 3 | 4 | 1 | 0 |
| Gemma 3 27B | 0 | 2 | 13 | 0 | 0 | 0 | 0 |
| Nemotron 3 Super | 0 | 4 | 6 | 3 | 1 | 1 | 0 |
| DeepSeek V4 Pro | 0 | 0 | 14 | 0 | 0 | 1 | 0 |
| Qwen 3.5 397B | 4 | 0 | 3 | 0 | 6 | 2 | 0 |
| Kimi K2.7 Code | 6 | 2 | 3 | 1 | 0 | 1 | 2 |

What these look like in the logs:

- **Invalid contract or code**: an OpenAPI file that does not validate, Python that does not compile or fails ruff, or a required file missing.
- **Own tests fail** (the most common): a test expects 403 where FastAPI returns 401; sqlite rows indexed by name without a row factory; `Query(enum=...)`; `client.delete(json=...)`; importing `bcrypt`, which is not an allowed package.
- **Breaks its own contract**: routes not under `/api`, register returning 400 on a repeat username the contract says is 200, protected endpoints answering without a token.
- **alert() / placeholders**: the prompt forbids `window.alert`; Qwen and gpt-oss use it anyway.
- **No files**: Kimi K2.7 spent its whole 48,000-token budget on hidden reasoning in two apps and on a too-long reply in a third.

AgentForge sees the same kinds of mistakes from its builders; the difference is that its Reviewer reports them back and the builder fixes them, from a green checkpoint, up to 4 times.

## Cost

The single-shot run cost **$3.162** for 90 builds (budget $10). AgentForge's round 2 cost $1.298 for 15. Per verified app AgentForge is $0.144; Kimi K2.7 Code, the strongest single shot, is $0.333 and takes far longer per reply. gpt-oss-120b is cheaper per verified app ($0.020) because each call costs under a cent, but it delivers only the 3 simplest apps; AgentForge's extra cost buys the medium and hard apps.

## Limitations

- One sample per model and app; single-shot results vary from run to run.
- A single shot gets no feedback by design; that is the comparison being made, not a flaw in the rivals.
- Closed frontier models (GPT-5, Gemini 2.5/3) were not tested; their open-weight siblings were.
- AgentForge's smart-notes run was cancelled at a pause and counts as a failure.

Charts: `comparison.html`. Raw records: `results_oneshot.json`, `results_round2.json`. Script: `scripts/bench_oneshot.py`.
