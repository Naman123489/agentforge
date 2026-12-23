# Frontend Agent — Development Plan & Capability Roadmap

**Agent:** Frontend Agent (`engine/agents/frontend.py`)
**Version:** 1.0 (with 3D/animation v3 extension)
**Status:** Active development
**Repository:** D:\agentforge

This document combines the current-state overview, known flaws, the recent 3D/animation implementation, and a revised phased implementation plan to bring the Frontend Agent to Lovable-tier competitiveness.

---

## 1. Current State: What the Frontend Agent Does

The Frontend Agent builds a React 19 + TypeScript (strict) + Vite frontend against the per-run OpenAPI contract.

### Workflow

1. **Contract validation.** Reads `task.contract_ref`. A missing or invalid contract returns `contract_change_requested` without spending on a model call.
2. **Scaffold.** Seeds the template (`engine/agents/templates/frontend/`) only when `frontend/package.json` is missing, preserving existing work.
   - Pins React 19.3, TypeScript 5.9.3, Vite 7.3.7.
   - Provides a hash router, `useAsync` (data on mount), `useAction` (form submits/mutations with `errorMessage`/`errorStatus`), UI components (`Button`, `Field`, `TextArea`, `Select`, `Card`, `Alert`, `Spinner`, `EmptyState`), and design tokens.
3. **Typed API client.** `frontend/src/api/generated.ts` is regenerated from the contract on every run via `frontend_context.generate_client`. One typed function per operation (`api.postLogin(body)`, `api.getLeaderboard(query)`, …). Enums become TypeScript unions so `tsc` enforces the contract. Bearer auth is handled from contract `security` blocks. The model never writes `fetch` and cannot edit this file.
4. **Model calls.** `router.call("frontend", …)` with `task_type`:
   - `code_frontend` for the first attempt;
   - `debug` while repairing;
   - `test_repair` for reviewer failures.
5. **File writes.** Each file is checked before writing: under `files_allowed`, no `..` paths, no `backend/`, no `generated.ts`/`package.json`/`package-lock.json`/`node_modules/`/`dist/`, no secrets.
6. **Checks.** npm install, `tsc --noEmit`, `vite build`, contract usage (every endpoint called via `api.*`, no raw `fetch`/XMLHttpRequest/axios), no placeholders (TODO/FIXME, lorem ipsum, `href="#"`, empty handlers, `alert()`), and served-with-backend smoke test. Real `tsc` errors are fed back with source context; mid-file replies are never written; regression guard restores the best attempt.
7. **Result.** `done` only when every check passes. Otherwise `failed`, `stopped` (budget/key/402), or `contract_change_requested`.

### Key strengths

- **Contract-driven:** typed API client generated from OpenAPI; TypeScript enforces payload/response shapes.
- **Typed client enforcement:** checks verify every contract endpoint is called through `api.*`, and no raw `fetch` is used.
- **Hook-based patterns:** `useAction` (mutations) and `useAsync` (data loading) with pending/error/done states, mirroring the backend's auth token flow (`getToken`/`setToken` with localStorage + 401 auto-clear).
- **Design system:** `ui.tsx` provides `AppShell`, `Page`, `AuthLayout`, `DataTable`, `Card`, `Field`, `Button`, `Alert`, `Spinner`, `EmptyState`, `Skeleton`, etc.
- **Quality checks:** tsc strict, vite build, placeholder detection, served-with-backend smoke test.

---

## 2. Recent Changes: 3D & Animation Capability (v3 Prompt)

The Frontend Agent can now generate 3D websites and animations using **React Three Fiber** (Three.js for React) and **Framer Motion**.

### New files created

| File | Purpose |
|------|---------|
| `engine/agents/templates/frontend/src/components/ThreeCanvas.tsx.tmpl` | Responsive WebGL canvas wrapper via React Three Fiber with OrbitControls |
| `engine/agents/templates/frontend/src/lib/useThreeScene.ts.tmpl` | Declarative 3D primitives: Box, Sphere, AmbientLight, PointLight |
| `engine/agents/templates/frontend/src/components/AnimatedElement.tsx.tmpl` | Framer Motion helpers: MotionCard, MotionButton, MotionList, fadeIn, staggerContainer |
| `engine/prompts/modules/frontend/three_d.md` | 3D rules agent prompt (v3 only) |
| `engine/prompts/modules/frontend/animations.md` | Animation rules agent prompt (v3 only) |

### Files modified

| File | Change |
|------|--------|
| `engine/agents/templates/frontend/package.json.tmpl` | Added `three`, `@types/three`, `@react-three/fiber`, `@react-three/drei`, `framer-motion`, `vitest`, `jsdom` |
| `engine/agents/frontend.py` | Auto-detects 3D/animation keywords in request; selects prompt v3; extra iterations (10) |
| `engine/agents/frontend_checks.py` | Validates 3D/animation usage: no raw THREE globals, `<ThreeCanvas>` wrapper required, explicit canvas height, Framer Motion best practices |
| `engine/prompts/roles.toml` | Added `frontend.v3` with `three_d` and `animations` modules |
| `engine/agents/backend.py` | Fixed `analyze_contract_complexity` calling `.get()` on `Endpoint` objects |
| `engine/router/task.py` | `TaskProfile.preferred_slot` changed to `Slot \| None` |
| `engine/router/policy.py` | Handles `None` preferred_slot by falling back to task-type default |

### How it works

1. **Auto-detection:** The Frontend Agent scans the user request and contract for 3D/animation keywords (three.js, webgl, framer motion, animation, animated, motion, parallax, particle, etc.)
2. **Prompt v3:** When 3D/animation is detected, the agent uses prompt version v3 which includes the `three_d` and `animations` rule modules
3. **Template components:** ThreeCanvas, AnimatedElement, and useThreeScene are scaffolded alongside the standard template
4. **Validation:** The `3d and animation` check validates proper usage (no raw THREE globals, explicit canvas height, no layout-property animations, etc.)

### Sample 3D scene

```tsx
<ThreeCanvas className="h-96 w-full" style={{ height: '400px' }}>
  <AmbientLight intensity={0.5} />
  <PointLight position={[10, 10, 10]} intensity={1} />
  <Box position={[-2, 0, 0]} color="#ef4444" />
  <Sphere position={[2, 0, 0]} color="#10b981" radius={1} />
</ThreeCanvas>
```

### Sample animated component

```tsx
<MotionCard whileHover={{ y: -5 }} whileTap={{ scale: 0.95 }}>
  <MotionButton>Get Started</MotionButton>
</MotionCard>

<MotionList items={scores} render={(score, i) => (
  <div key={score.id}>{score.value}</div>
)} />
```

---

## 3. Remaining Flaws & Gaps (vs Lovable-tier builders)

| # | Gap | Impact | Why it matters |
|---|-----|--------|----------------|
| 1 | **No Auth State Management** (Critical — relates to `run_bb39dd2be623`) | High | `generated.ts` provides `getToken()`/`setToken()` but there is no `AuthContext` or `useAuth` hook. The model must invent auth state per project. `LoginPage.tsx` can import `login` but never call it → infinite login loop. |
| 2 | **No Form Validation Library** | High | Raw `Field` inputs with manual validation. No `react-hook-form`/`zod`. Validation logic is hand-rolled per form; error display is inconsistent. |
| 3 | **Minimal State Management** | Medium | No global state (Zustand, Redux, Context beyond what the model writes). Each page manages its own `useState`. Multi-resource apps have ad-hoc state sync. |
| 4 | **No Data Fetching Library** | Medium | `useAsync`/`useAction` are hand-rolled wrappers around `fetch`. No TanStack Query/SWR for caching, deduping, background refetch, optimistic updates, or retry logic. |
| 5 | **Primitive Routing** | Medium | `useHashRoute` is a ~15-line hash router. No nested routes, no route params with loaders, no `react-router-dom`. Multi-resource apps (`/projects/:id/tasks`) require the model to build routing from scratch. |
| 6 | **No Error Boundaries** | Medium | No React error boundaries. A component crash blanks the whole page. No retry UI. |
| 7 | **No Testing Infrastructure** | High | Package.json now has `vitest` (added for 3D work) but no `test` script, no React Testing Library. No unit/component/E2E tests for the frontend itself. |
| 8 | **Weak Single-Page-Per-Route Pattern** | Low | No enforced pattern for layout nesting (dashboard vs auth layout), route-level data loading (loaders), shared layout state (sidebar collapse, theme). |
| 9 | **Visual QA Not Integrated** | Medium | Visual QA (1440px + 390px screenshots + form submission) runs in the Reviewer, not as a frontend check. The frontend agent never sees its own visual output. |
| 10 | **No Accessibility Automation** | Low | Accessibility rules exist in `quality_v2.md` but no `axe-core`/jest-axe integration. |
| 11 | **No Progressive Enhancement / Offline** | Low | No service worker, no offline fallback, no optimistic UI. |
| 12 | **No Production Build Optimization** | Low | Vite config is minimal: no code splitting strategy, no bundle analysis, no `manualChunks`. |

---

## 4. Revised Implementation Plan

The plan below is **revised to account for work already completed** (3D/animation v3 capability). Items marked **✅ Done** are complete. Items marked **□ Pending** remain.

### Phase 1: Auth & State Foundation (Immediate — unblocks E2E auth flow)

| # | Change | Effort | Status |
|---|--------|--------|--------|
| 1.1 | Add `src/context/AuthContext.tsx` + `src/hooks/useAuth.ts` to template | 0.5 day | □ Pending |
| 1.2 | Add login/register page pattern that calls `login()` after `api.postLogin()` | 0.5 day | □ Pending |
| 1.3 | Add route guard / protected route wrapper component | 0.5 day | □ Pending |
| 1.4 | Frontend check: assert `useAuth` is imported and `login()` is called after login | 0.5 day | □ Pending |

**Why first:** Directly fixes the `run_bb39dd2be623` class of bug (token never stored after login). This is now the highest-priority frontend work since E2E auth flow verification (Reviewer gate) is already complete.

### Phase 2: Data & Forms (Competitive with basic Lovable)

| # | Change | Effort | Status |
|---|--------|--------|--------|
| 2.1 | Add `react-hook-form` + `zod` to `package.json` + template examples | 1 day | □ Pending |
| 2.2 | Add TanStack Query (`@tanstack/react-query`) for caching, deduping, background refetch | 1 day | □ Pending |
| 2.3 | Replace hand-rolled `useAsync`/`useAction` data patterns with `QueryClient` + `useQuery`/`useMutation` | 1 day | □ Pending |
| 2.4 | Add `react-router-dom` with nested routes and loaders (replace `useHashRoute`) | 1 day | □ Pending |
| 2.5 | Add error boundary component + retry UI | 0.5 day | □ Pending |

### Phase 3: Testing & Quality (Reliability)

| # | Change | Effort | Status |
|---|--------|--------|--------|
| 3.1 | Add `test` script + Vitest + React Testing Library to `package.json` (Vitest already added for 3D work) | 0.5 day | □ Pending |
| 3.2 | Frontend check: component tests for login/register forms (render, submit, error states) | 1 day | □ Pending |
| 3.3 | Add `axe-core` accessibility check | 1 day | □ Pending |
| 3.4 | Frontend check: `npm test` passes (required) | 0.5 day | □ Pending |
| 3.5 | Visual QA moves into frontend agent's own loop (not just Reviewer) | 1 day | □ Pending |

### Phase 4: Polish & Production (Lovable-tier)

| # | Change | Effort | Status |
|---|--------|--------|--------|
| 4.1 | Add optimistic updates for create/edit/delete via TanStack Query | 1 day | □ Pending |
| 4.2 | Add skeleton states + transitions (Framer Motion or CSS-only) | 0.5 day | □ Pending |
| 4.3 | Add service worker / offline fallback | 1 day | □ Pending |
| 4.4 | Bundle optimization: code splitting by route, `manualChunks` | 0.5 day | □ Pending |
| 4.5 | Theme support (dark/light) via CSS variables | 0.5 day | □ Pending |
| 4.6 | Print-friendly styles, PWA manifest | 0.5 day | □ Pending |

### Phase 5: Agent Capabilities (Self-improvement)

| # | Change | Effort | Status |
|---|--------|--------|--------|
| 5.1 | Frontend agent complexity-aware model selection (like backend) | 1 day | □ Pending |
| 5.2 | Failure memory for frontend repairs | 1 day | □ Pending |
| 5.3 | Visual QA self-repair loop (agent sees its own screenshots) | 2 days | □ Pending |
| 5.4 | Component library extraction (reusable components across pages) | 1 day | □ Pending |

---

## 5. Recommended Immediate Next Steps

Given that the **E2E auth flow is now complete** (Reviewer owns the gate, Backend/Planner owns contract consumability) and **3D/animation capability is implemented**, the frontend hardening priorities are:

1. **Add `AuthContext` + `useAuth` to the template** — highest impact, directly fixes the `run_bb39dd2be623` class of bug. Unblocks E2E auth flow verification.
2. **Add `react-hook-form` + `zod`** — forms are the most common frontend failure point.
3. **Add `react-router-dom`** — hash routing doesn't scale to multi-resource apps.
4. **Add Vitest + React Testing Library** (`vitest` already in `package.json` from 3D work; need `test` script + `React Testing Library`) — no testing infrastructure is a major gap vs Lovable.

---

## 6. Test Status

| Test Suite | Result |
|------------|--------|
| `tests/test_frontend_agent.py` | 23 passed, 1 skipped (real toolchain) |
| `tests/test_prompts.py` | 6 passed (v1 byte-identical baseline preserved) |
| `tests/test_planner_agent.py` | 23 passed, 1 pre-existing stale assertion (`test_gives_up_after_max_attempts` expects "3 attempts" but code uses 6) |
| `tests/test_reviewer_integration.py` | 11 passed |
| `tests/test_contract_negotiation.py` | 2 passed |

The v1 prompt baseline (`fixed_stack.md`, `typescript_pitfalls.md`, `design.md`) is preserved byte-for-byte. 3D/animation content lives only in v3 modules (`three_d.md`, `animations.md`).

---

## 7. Files Reference

| File | Role |
|------|------|
| `engine/agents/frontend.py` | Frontend agent: run loop, checks, model calls, 3D/animation auto-detection |
| `engine/agents/frontend_checks.py` | Checks: required files, generated client, contract usage, placeholders, 3D/animation, toolchain, served-with-backend |
| `engine/agents/frontend_context.py` | Contract → TypeScript types + typed API client generation |
| `engine/agents/templates/frontend/` | Scaffold template: package.json, vite config, tsconfig, main.tsx, App.tsx, ui.tsx, lib/*, styles.css |
| `engine/prompts/modules/frontend/` | Prompt modules: identity, fixed_stack, typescript_pitfalls, product_requirements, design, output_format, contract_change, quality_v2, three_d, animations |
| `engine/prompts/roles.toml` | Role → prompt module mapping: frontend.v1, frontend.v2, frontend.v3 |
