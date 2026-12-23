# Backend Agent Development Plan — Startup-Grade Capability

**Agent:** Backend Agent (`engine/agents/backend.py`)
**Version:** 1.0
**Status:** Proposed
**Goal:** Evolve the Backend Agent from a simple CRUD builder into a startup-grade agent capable of completing complex, multi-resource FastAPI + SQLite backends — competitive with Lovable-tier agent builders, but powered by multiple open-weight model API keys.

---

## 1. Vision

The Backend Agent should be able to:
- Implement any OpenAPI 3.1 contract with up to 25+ endpoints across 5+ related database tables.
- Support role-based access control (RBAC), token expiration, and refresh.
- Generate modular, maintainable code (routers, services, models, database) — not a monolithic `app.py`.
- Negotiate contract defects with the Planner instead of killing the run.
- Self-heal across retries with failure memory and regression guards.
- Select model slots by task complexity (Slot B for routine CRUD, Slot A for relational/security logic).

---

## 2. Current State vs. Target State

| Capability | Current (MVP) | Target (Startup-Grade) |
|------------|---------------|------------------------|
| Endpoints | 1–5 simple CRUD | 25+ multi-resource |
| Auth | Bearer token, no expiry | RBAC, refresh, password reset |
| Database | SQLite, `CREATE TABLE IF NOT EXISTS` | Migrations, indexes, foreign keys, cascades |
| Structure | Monolithic `app.py` | Modular: `routers/`, `services/`, `database.py`, `auth.py` |
| Testing | Pytest + contract test (happy path) | Integration, edge cases, performance, auth failure |
| Contract issues | `ContractChangeRequest` kills run | Bidirectional negotiation loop with Planner |
| Model selection | Slot B → A on failure | Complexity-aware upfront slot selection |
| Retry logic | Max 4 attempts, simple | Failure memory, regression guard, best-version restore |

---

## 3. Development Roadmap (6 Phases)

### Phase 1: Foundation — Hardening (Weeks 1–2)
Make the current agent reliable before adding complexity.

| # | Change | Effort | Risk |
|---|--------|--------|------|
| 1.1 | Add global exception handler to `app.py.tmpl` (IntegrityError → 409, ValueError → 400, Exception → 500) | 1 day | Low |
| 1.2 | Add token expiration (`expires_at`) to `tokens` table; validate in `current_user` | 2 days | Low |
| 1.3 | Add `CREATE INDEX IF NOT EXISTS` examples to template | 1 day | Low |
| 1.4 | Strict CORS (replace `allow_origins=["*"]`) | 0.5 day | Low |
| 1.5 | Security headers middleware (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`) | 0.5 day | Low |
| 1.6 | Database indexes on filtered/joined columns | 1 day | Low |

**Exit criteria:** 10/10 verified on simple CRUD contracts; zero critical bandit findings.

---

### Phase 2: Modular Architecture (Weeks 3–4)
Split the monolithic template into a maintainable package structure.

| # | Change | Effort | Risk |
|---|--------|--------|------|
| 2.1 | Template refactor: `main.py`, `database.py`, `models.py`, `auth.py`, `routers/__init__.py`, `routers/users.py`, `routers/tasks.py` | 3 days | Medium |
| 2.2 | Prompt update: teach model the modular structure | 2 days | Low |
| 2.3 | Import management: relative imports (`from ..database import get_conn`) | 1 day | Medium |
| 2.4 | Test structure: split `test_app.py` into `test_auth.py`, `test_projects.py`, `test_tasks.py` | 2 days | Low |
| 2.5 | OpenAPI tag support: group endpoints by resource tag | 1 day | Low |

**Exit criteria:** Agent generates a 20-endpoint backend across 5+ files with no import errors; all tests pass.

---

### Phase 3: Relational Data & Migrations (Weeks 5–7)
Handle multi-resource contracts with foreign keys and schema evolution.

| # | Change | Effort | Risk |
|---|--------|--------|------|
| 3.1 | Foreign key support: `FOREIGN KEY ... ON DELETE CASCADE` in template | 2 days | Medium |
| 3.2 | Migration runner: `migrations/001_initial.sql`, `migrations/002_add_tasks.sql` (up/down SQL) | 4 days | High |
| 3.3 | Nested resource endpoints: `GET /api/projects/{id}/tasks` | 3 days | Medium |
| 3.4 | Transaction support: multi-statement writes in `with conn:` | 1 day | Low |
| 3.5 | Query optimization: indexes, `ORDER BY`, `LIMIT` on lists | 2 days | Low |

**Exit criteria:** Agent builds a 3-table relational schema (users, projects, tasks) with foreign keys; all contract tests pass.

---

### Phase 4: Advanced Auth & Authorization (Weeks 8–10)
Move from simple bearer auth to RBAC and session management.

| # | Change | Effort | Risk |
|---|--------|--------|------|
| 4.1 | Role-based access: `role` column (`admin`, `manager`, `member`); `@require_role` decorator | 3 days | Medium |
| 4.2 | Permission system: resource-level `can_edit`, `can_delete`, `can_view` | 3 days | High |
| 4.3 | Token refresh endpoint; token rotation | 2 days | Medium |
| 4.4 | Password reset: request + confirm endpoints | 2 days | Medium |
| 4.5 | Rate limiting: simple in-memory (5 req/sec per IP) | 2 days | Low |

**Exit criteria:** Agent builds admin-only, manager-only, and member-only endpoints; cross-user access denied with 403.

---

### Phase 5: Testing & Quality Assurance (Weeks 11–13)
Move from happy-path to comprehensive coverage.

| # | Change | Effort | Risk |
|---|--------|--------|------|
| 5.1 | Integration tests: live uvicorn server + httpx smoke test | 3 days | Low |
| 5.2 | Edge case tests: invalid enums, missing fields, wrong types, boundary dates | 3 days | Low |
| 5.3 | Auth failure tests: expired token, revoked token, cross-user access | 2 days | Low |
| 5.4 | Performance tests: 100 concurrent requests, <200ms response | 2 days | Medium |
| 5.5 | Contract drift detection: auto-detect implementation drift | 3 days | Medium |
| 5.6 | Security scanning: bandit with stricter rules, SQL injection detection | 2 days | Low |

**Exit criteria:** 90%+ code coverage; zero high-severity bandit findings; integration tests pass against live server.

---

### Phase 6: Collaboration & Self-Improvement (Weeks 14–16)
Make the Backend Agent a collaborative partner, not a code generator that fails silently.

| # | Change | Effort | Risk |
|---|--------|--------|------|
| 6.1 | Contract negotiation loop: Backend proposes contract amendments; Planner reviews | 5 days | High |
| 6.2 | Failure memory: agent remembers "last time I tried X, it failed because Y" across retries | 3 days | Medium |
| 6.3 | Complexity-aware model selection: route simple CRUD to Slot B, complex to Slot A immediately | 2 days | Low |
| 6.4 | Regression-aware retries: restore best version + explain failure to model | 2 days | Low |
| 6.5 | Template library: simple CRUD, relational SaaS, multi-tenant templates | 4 days | Medium |
| 6.6 | Self-documenting code: auto-generate docstrings, route summaries | 3 days | Low |

**Exit criteria:** Agent resolves contract ambiguities through negotiation; zero infinite retry loops; 85% first-attempt success on complex contracts.

---

## 4. Risk Register

| Risk | Probability | Impact | Mitigation |
|------|-------------|--------|------------|
| Model generates circular imports | High | Medium | Template enforces import order; ruff catches it; agent retries |
| Migration breaks existing data | Low | High | Additive-only migrations; down.sql provided; backup before migration |
| Contract negotiation loops forever | Medium | High | Hard cap of 2 rounds; fallback to best-effort implementation |
| SQLite locking under concurrency | Medium | Medium | WAL mode; connection timeout; one connection per request |
| Agent hallucinates field names | High | Medium | Contract test validates exact field names; agent retries with error log |
| Token security bypass | Low | Critical | Template enforces `current_user` dependency; bandit scans |

---

## 5. Success Metrics

| Metric | Current | Target |
|--------|---------|--------|
| First-attempt success (simple CRUD) | ~70% | >90% |
| First-attempt success (complex relational) | ~30% | >70% |
| Average retries per build | 2.5 | <1.5 |
| Contract negotiation rate | 0% | 15% |
| Security findings (bandit critical/high) | ~3 | 0 |
| End-to-end verified apps (15-app benchmark) | 9/15 | 13+/15 |
| Average cost per verified app | $0.144 | <$0.12 |

---

## 6. Immediate Next Steps (This Sprint)

1. Add global exception handler to `app.py.tmpl`
2. Add token expiration to `tokens` table schema
3. Add `CREATE INDEX IF NOT EXISTS` examples to template
4. Update `architecture_v2.md` prompt to mandate modular structure for >10 endpoints
5. Add contract negotiation test case to `tests/` (fake contract with intentional ambiguity)

---

## 7. Files to Modify

| File | Change |
|------|--------|
| `engine/agents/templates/backend/app.py.tmpl` | Exception handlers, token expiration, index examples |
| `engine/prompts/modules/backend/architecture_v2.md` | Modular structure mandate |
| `tests/test_contract_negotiation.py` | New test for CCR negotiation |
