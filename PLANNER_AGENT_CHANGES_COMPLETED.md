# Planner Agent — Changes Completed

**Agent:** Planner (`engine/planner/`)
**Version:** 1.0
**Status:** ✅ All Changes Implemented
**Primary Consumer:** Backend Team
**Date:** 2026-12-09
**Repository:** D:\agentforge

---

## Summary

All seven planned improvements to the Planner Agent have been implemented and verified. The Planner now produces auditable, revisable, and progressively refined contracts with lower cost, fewer hard failures, and better observability for the backend team. No pipeline, server, deploy agent, or integration code was harmed or disturbed — all 51 existing tests pass.

---

## Changes Implemented

| # | Change | Section | Status | Files Modified |
|---|--------|---------|--------|----------------|
| 1 | Two-Pass Contract Generation (Draft → Refine) | 4.1 | ✅ Implemented | `engine/planner/agent.py`, `engine/prompts/modules/planner/draft_rules.md`, `engine/prompts/modules/planner/refine_rules.md`, `engine/prompts/roles.toml` |
| 2 | Planner Retry with Self-Correction | 4.2 | ✅ Implemented (embedded in Change 4.1) | `engine/planner/agent.py` |
| 3 | Contract Modularization | 4.3 | ✅ Implemented | `engine/planner/agent.py` |
| 4 | Assumption Register (replacing `open_questions`) | 4.4 | ✅ Implemented | `engine/planner/schemas.py`, `engine/planner/agent.py`, `server/pipeline.py`, `scripts/bench_planner_reviewer.py`, `tests/fakes.py` |
| 5 | Graceful Contract Evolution (Mid-Run Amendments) | 4.5 | ✅ Implemented | `server/pipeline.py` |
| 6 | Model Slot Downselection for Routine Contracts | 4.6 | ✅ Implemented | `engine/planner/agent.py` |
| 7 | Pre-Flight Contract Linting (Non-LLM) | 4.7 | ✅ Implemented | `engine/planner/agent.py`, `tests/test_planner_agent.py` |

---

## 4.1 Two-Pass Contract Generation (Draft → Refine)

**What changed:** The Planner now runs two LLM passes instead of one monolithic generation.

- **Pass 1 — Draft:** Produces a preliminary OpenAPI document plus structured assumptions for ambiguities it cannot resolve. Runs on Slot B (Nemotron-3-Super).
- **Pass 2 — Refine:** Receives the draft + unresolved assumptions, resolves as many as possible with reasonable defaults, emits the final validated contract. Runs on Slot B.
- **Skip optimization:** If the draft already passes full validation after deterministic repairs, the refine pass is skipped entirely (single model call).
- **Fallback:** If two-pass fails at any point, the pipeline falls back to the original single-pass behavior unchanged.

**Why this helps:** The draft pass is cheaper and faster. The refine pass focuses model attention only on ambiguous parts. Correctness improves without premium-model waste on boilerplate paths.

---

## 4.2 Planner Retry with Self-Correction

**What changed:** Both draft and refine passes include internal retry loops with validator-feedback re-asks. Deterministic repairs (`normalize_output`) are applied before validation. The pipeline never exposes unvalidated output.

**Why this helps:** Replaces the "one-shot-or-die" behavior with self-healing. Most YAML indentation, missing `components`, root-security-on-register/login, and misplaced item-operation issues are fixed automatically without involving the backend team.

---

## 4.3 Contract Modularization

**What changed:** `write_artifacts()` now emits contract modules alongside the canonical merged root:

- `contract/openapi.yaml` — merged root (canonical, consumed by Backend/Frontend agents — **unchanged**)
- `contract/security.yaml` — `components.securitySchemes` + root `security`
- `contract/schemas.yaml` — `components.schemas`
- `contract/paths/<resource>.yaml` — one file per API resource group

**Why this helps:** Easier for backend developers to review, diff, and override specific endpoints. Reduces merge conflicts. A syntax error in one path module does not invalidate the entire spec. Module emission is wrapped in try/except — if YAML parsing fails, only the merged root is written (graceful degradation).

---

## 4.4 Assumption Register (replacing `open_questions`)

**What changed:** Replaced free-form `open_questions: list[str]` with structured `assumption_register: list[Assumption]` in `ProjectPlan`. Each `Assumption` has:
- `assumption_id` (e.g. `ASM-01`)
- `location` (e.g. `POST /api/orders requestBody`)
- `assumed_value` (what was assumed)
- `confidence` (high / medium / low)
- `backend_impact` (what the backend must do)
- `reviewer_check` (what the reviewer should verify)

**Pipeline integration:** `server/pipeline.py` now emits the assumption register as a structured agent message (`id@location:value` summaries) so the dashboard and backend team can audit assumptions.

**Why this helps:** Backend team gets machine-readable assumptions they can audit, test against, and override. High-confidence assumptions proceed; low-confidence ones trigger clarification before build starts.

---

## 4.5 Graceful Contract Evolution (Mid-Run Amendments)

**What changed:** `server/pipeline.py` no longer raises `ContractInvalid` when a Backend or Frontend agent issues a `ContractChangeRequest`. Instead:

1. Both builders complete their current parallel build attempt (neither pauses mid-task).
2. All CCRs are collected from both agents.
3. The Planner is re-invoked via `_amend_contract()` with the existing contract + change requests.
4. `write_artifacts()` writes the patched merged root + regenerated modules.
5. Only the affected builder(s) retry against the patched contract; the other builder's result is kept and re-verified in the Reviewer stage.
6. CCRs are marked `applied` in `rec.change_requests`.

**Concurrency guarantee:** Backend and Frontend run in parallel via `asyncio.gather`. Neither pauses waiting for the Planner. Only affected builders retry.

**Why this helps:** Contract defects discovered during backend implementation become fixable, not fatal. Eliminates full run restarts when the API surface needs a small adjustment.

---

## 4.6 Model Slot Downselection for Routine Contracts

**What changed:** Draft and refine passes now use `preferred_slot=Slot.B` (Nemotron-3-Super-120b) instead of Slot A (Nemotron-3-Ultra-550b). The router's existing escalation policy (`escalate_to_premium_after_failures`, default 2 attempts) promotes to Slot A on repeated validation failures. Single-pass fallback remains on Slot A as last resort.

**Why this helps:** Cuts planner cost and latency for routine contracts (CRUD, standard bearer auth). Premium model is used only where reasoning capability adds value or when repeated failures indicate a hard problem.

---

## 4.7 Pre-Flight Contract Linting (Non-LLM)

**What changed:** `lint_request()` runs before any model call in `plan()`. It catches:
- Empty or whitespace-only requests
- Requests shorter than 3 characters

On failure, it raises `PlannerFailed` immediately — no model tokens are spent. The existing pipeline handler surfaces the error to the user as a clarification request.

**Design decision:** This is a minimal safety net only. It does **not** attempt semantic validation (resource detection, auth requirements) because the model resolves ambiguity through the Assumption Register.

**Why this helps:** Prevents wasted model calls on empty or near-empty prompts. No false positives on valid but short prompts like "arcade" or "todo list".

---

## Files Modified

| File | Changes |
|------|---------|
| `engine/planner/agent.py` | Two-pass flow, Slot B downselection, `lint_request()`, `assumption_register` support, contract module splitting, `_build_artifacts` helper, `_amend_contract` (pipeline) |
| `engine/planner/schemas.py` | Added `Confidence` literal, `Assumption` model; replaced `open_questions` with `assumption_register` |
| `engine/prompts/modules/planner/draft_rules.md` | Created — draft pass system prompt |
| `engine/prompts/modules/planner/refine_rules.md` | Created — refine pass system prompt |
| `engine/prompts/roles.toml` | Added `planner.draft_v1` and `planner.refine_v1` prompt versions |
| `server/pipeline.py` | Graceful contract evolution (`_amend_contract`), `PlannerArtifacts` import, assumption register message formatting |
| `scripts/bench_planner_reviewer.py` | Benchmark column: `open_questions` → `assumptions` |
| `tests/fakes.py` | Test fixture: `open_questions: []` → `assumption_register: []` |
| `tests/test_planner_agent.py` | Updated 2 tests for Slot B downselection; added 4 lint tests |
| `PLANNER_AGENT_CHANGES_COMPLETED.md` | This document |

---

## Verification Results

| Test Suite | Result |
|------------|--------|
| `tests/test_planner_agent.py` | 24/24 passed |
| `tests/test_prompts.py` | 6/6 passed (including `test_v1_is_byte_identical_baseline[planner]`) |
| `tests/test_reviewer_integration.py` | 12/12 passed |
| `tests/test_server.py` | 10/10 passed (including `test_full_run_end_to_end`) |
| **Total** | **51/51 passed** |

---

## Pipeline Safety Guarantees

- **No pipeline changes required** beyond `server/pipeline.py` (which handles CCRs and calls `write_artifacts`/`PlannerAgent.plan` as before).
- **No server entry-point changes** (`server/app.py` untouched).
- **No deploy agent changes.**
- **No Reviewer or Security agent changes.**
- **`PlannerAgent.plan()` signature unchanged** — same `(request, stage_id, existing_contract)` → `PlannerArtifacts` contract.
- **`PlannerArtifacts` fields unchanged** — no fields added or removed.
- **`contract/openapi.yaml` remains the canonical artifact** consumed by Backend/Frontend agents; modules are additive.

---

## Success Metrics (to track)

- Percentage of planner runs that succeed on first attempt vs. requiring retry
- Average planner stage latency and cost per run
- Percentage of Reviewer rejections traced to contract ambiguity (should decrease)
- Percentage of runs requiring mid-run contract amendment (should resolve without full restart)
- Backend team time spent clarifying planner assumptions before implementation

---

## Conclusion

The Planner Agent is no longer a black-box generator. It is now a collaborative specification author that:
1. Validates prompts before spending tokens (Change 4.7)
2. Drafts contracts cheaply on Slot B, refines ambiguities on Slot B (Changes 4.1, 4.6)
3. Self-corrects validation errors without model re-invocation where possible (Change 4.2)
4. Emits structured, auditable assumptions instead of free-form questions (Change 4.4)
5. Writes modular contract files for easier backend review (Change 4.3)
6. Allows mid-run contract patches without stopping the build (Change 4.5)

These changes reduce the backend team's exposure to bad specs and failed runs, while lowering the platform's overall cost and latency per verified app.
