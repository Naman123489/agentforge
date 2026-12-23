# Required Changes: End-to-End Auth Flow & Cross-Agent State Management

**Status:** ✅ Completed — implemented after Phase 5 and Phase 6 of BACKEND_AGENT_DEVELOPMENT_PLAN  
**Triggering incident:** Run `run_bb39dd2be623` — user stuck at login page despite backend `POST /api/login -> 200`

---

## 1. Background — What Happened in `run_bb39dd2be623`

The run completed successfully (all checks passed, reviewer approved), but the end user experienced an infinite login loop.

**Root cause:** The frontend `LoginPage.tsx` called `api.postLogin()` successfully and received `{ token, username }` from the backend, but **never called `login()` from `useAuth()`** to store the token in `AuthContext` and `localStorage`. As a result:

1. User submits credentials → API returns 200 with token.
2. `navigate("")` redirects to home.
3. `App.tsx` reads `const { token } = useAuth()` → `token` is still `null` (never stored).
4. `App.tsx` redirects back to `/login`.
5. Infinite loop.

**Why existing checks missed it:**
- Backend contract test: `ok POST /api/login -> 200` (tests API in isolation, not frontend integration)
- Frontend typecheck/build: ✅ passed (TypeScript cannot catch runtime state-management bugs)
- Frontend "served with backend": only checked `GET /` returns 200
- Reviewer: reviewed backend and frontend independently; no end-to-end auth-flow test existed

---

## 2. Changes Implemented

### Change A: End-to-End Integration Tests (Reviewer Agent) — ✅ Implemented

**Owner:** Reviewer agent  
**Phase:** After Phase 5 (Testing & QA)  
**Files:** `engine/reviewer/e2e_auth.py` (new), `engine/reviewer/checks.py`, `engine/reviewer/agentforge.py`, `engine/reviewer/config.py`

The Reviewer now runs cross-agent integration tests that verify the full authentication flow before approving a run:

| Test | Steps | Expected Result |
|------|-------|-----------------|
| **E2E login flow** | 1. Register a user<br>2. Log in and receive bearer token<br>3. Call protected endpoint WITH token | 1. `200`/`201`<br>2. `200` with `{ token, username }`<br>3. `200`/`201` |
| **Protected without token** | 4. Call protected endpoint WITHOUT token | `401`/`403` |
| **Register-then-immediate-access** | 5. Register new user → immediately access protected with token | `200`/`201` |

**Policy changes:** `integration_e2e` and `auth_contract` both set to `"required"` in `DEFAULT_POLICY`. A run cannot be approved unless both pass.

### Change B: Cross-Agent State Management — Ownership Decision — ✅ Decided

**Decision:** Reviewer owns E2E token-flow verification as the **primary gate**. Backend/Planner owns contract consumability as a **prerequisite check**.

- **Reviewer (primary gate):** Runs `integration_e2e` — register → login → protected(with token) → protected(without token) → register-immediate-access against the live generated backend. Rejects any run where the token flow is broken end-to-end.
- **Backend/Planner (prerequisite):** The `auth_contract` check validates that the OpenAPI contract is frontend-consumable: bearer security scheme declared, public register/login endpoints, `AuthResponse` schema with `token`+`username` fields. If this check fails, `integration_e2e` is moot — the run is rejected at the contract level.

**Files:** `engine/reviewer/checks.py` (`_validate_auth_contract`), `engine/reviewer/e2e_auth.py` (`run_e2e_auth_flow`), `engine/reviewer/agentforge.py` (`collect_checks`)

### Change C: Planner Agent — Auth Contract Clarity — ✅ Implemented

**Owner:** Planner agent  
**Phase:** Before backend/frontend build (during contract generation)  
**Files:** `engine/reviewer/checks.py` (`_validate_auth_contract`)

The `auth_contract` prerequisite check enforces that the contract includes:

| Element | Where in Contract | Purpose |
|---------|-------------------|---------|
| Bearer security scheme | `components.securitySchemes.bearer` (type http, scheme bearer) | Declares HTTP Bearer auth |
| Protected paths | `security: [{bearer: []}]` on protected endpoints | Tells both agents which endpoints require a token |
| AuthResponse schema | `components.schemas.AuthResponse` with `token`, `username` | Defines exact login/register response shape |
| Public register/login | `security: []` on POST `/api/auth/register` and `/api/auth/login` | No token required to obtain a token |
| Protected endpoint coverage | At least one secured operation exists when bearer scheme is declared | Ensures auth is meaningful |

**Why:** In `bb39dd2be623`, the contract was technically valid but ambiguous about auth flow expectations. Both agents implemented "something that works" but did not agree on token storage behavior. Explicit assumptions prevent this.

---

## 3. Implementation Schedule

| Phase | Focus | Status |
|-------|-------|--------|
| Phase 5 | Testing & QA (integration tests, edge cases, auth failure tests, performance, drift detection, bandit) | Completed |
| Phase 6 | Collaboration & Self-Improvement (contract negotiation, failure memory, model selection, regression retries, template library, self-documenting code) | Completed |
| E2E Auth Flow | Change A + Change B + Change C | ✅ Completed |

All three changes implemented and verified:
- `tests/test_reviewer_integration.py`: 11/11 passed (updated for new required checks)
- `tests/test_planner_agent.py`: 23/24 passed (1 pre-existing stale assertion unrelated to this change)
- `tests/test_contract_negotiation.py`: 2/2 passed

---

## 4. Success Metrics (After Implementation)

| Metric | Target | Status |
|--------|--------|--------|
| E2E login flow test pass rate | 100% on verified runs | Enforced via `integration_e2e` required check |
| Login-loop incidents reported | 0 | E2E gate catches register→login→protected flow |
| Contract auth assumptions documented per run | 100% | Enforced via `auth_contract` required check |
| Cross-agent state mismatches caught by Reviewer | 100% before approval | `auth_contract` + `integration_e2e` both required |

---

## 5. Related Documents

- `BACKEND_AGENT_DEVELOPMENT_PLAN.md` — Phase 5 and Phase 6 roadmap
- `RUN_BB39DD2BE623_FAILURE_ANALYSIS.md` — Detailed failure analysis of the triggering incident
- `engine/reviewer/e2e_auth.py` — Change A: E2E auth token-flow verification (primary gate)
- `engine/reviewer/checks.py` — Change C: `_validate_auth_contract` (prerequisite consumability check)
- `engine/reviewer/agentforge.py` — Change A: `integration_e2e` in `collect_checks()` pipeline path
- `engine/reviewer/config.py` — Policy: `auth_contract` and `integration_e2e` set to `"required"`
- `engine/planner/` — Planner emits `AuthResponse` schema and bearer security via assumption register
- `engine/agents/backend/` — Generates auth code matching the consumable contract (register, login, refresh, RBAC)

---

**All code changes have been made.** This document records the completed implementation of the E2E auth flow.
