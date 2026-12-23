# Failure Analysis — AgentForge Run `run_bb39dd2be623`

**Run ID:** `run_bb39dd2be623`  
**Prompt:** "Build a recipe manager app. Users can register and log in. Authenticated users can create, edit, and delete their own recipes..."  
**Date:** 2026-12-13  
**Final Status:** Done (verified) — but user experienced being stuck at the login page  
**Document Purpose:** Record the failure, what should have happened, and the recommended solution for future agent development.

---

## 1. The Issue

### Symptom
After a successful login attempt in the browser, the user is immediately redirected back to the login page. The login loop repeats indefinitely. The user cannot access the authenticated portion of the app (recipe list, create, edit, favorites).

### Root Cause
**Frontend state-management bug in `LoginPage.tsx` + `AuthContext.tsx`.**

In `LoginPage.tsx`:
```tsx
const { login } = useAuth();           // imported but NEVER called
const loginAction = useAction((creds: PostLoginRequest) => api.postLogin(creds));

const handleSubmit = async (e) => {
    await loginAction.run({ username, password });  // API call succeeds, token received
    if (loginAction.done) {
      navigate("");                         // navigates to home
    }
};
```

The flow:
1. User submits credentials.
2. `loginAction.run()` calls `api.postLogin()` → backend returns `200` with `{ token, username }`.
3. `loginAction.done` becomes `true`.
4. `navigate("")` redirects to home.
5. `App.tsx` re-renders and reads `const { token } = useAuth()` → **`token` is still `null`** because it was never stored.
6. `App.tsx` redirects back to `/login`.
7. Infinite loop.

### Why the Backend Was Not at Fault
The backend `POST /api/login` endpoint works correctly:
- Contract test confirmed: `ok POST /api/login -> 200`
- `auth.py` uses consistent PBKDF2-HMAC-SHA256 hashing for both register and login
- `issue_token()` creates a valid bearer token with 1-hour expiry
- `get_current_user()` validates token + expiration + revocation status

All 23 backend pytest tests passed. The backend contract test passed.

---

## 2. What Should Have Happened

### Correct Login Flow
1. User submits username + password on `/login`.
2. Frontend calls `POST /api/login`.
3. Backend validates credentials, issues a bearer token, returns `{ token, username }`.
4. Frontend **stores the token** in `AuthContext` (via `login()` or `setToken()`) and in `localStorage`.
5. `App.tsx` detects `token !== null` and renders the authenticated shell (`AppShell`) with recipe pages.
6. User is redirected to `/` (home / recipe list).

### Correct Code Pattern
`LoginPage.tsx` should call the `login()` function from `useAuth()` after a successful API response:

```tsx
const { login } = useAuth();
const loginAction = useAction((creds) => api.postLogin(creds));

const handleSubmit = async (e) => {
    await loginAction.run({ username, password });
    if (loginAction.done && loginAction.error === null) {
      // The token from the API response must be stored in AuthContext
      login(username, password);   // <-- this was missing
      navigate("");
    }
};
```

Or, alternatively, `api.postLogin()` should return the token and `LoginPage` should call `setToken(res.token)` directly.

---

## 3. Why the Agents Did Not Catch This

| Check | Result | Why It Missed the Bug |
|-------|--------|----------------------|
| Backend contract test | ✅ Passed | Tests the API in isolation (`POST /api/login -> 200`), not the frontend integration |
| Backend pytest | ✅ Passed (23 tests) | Tests auth endpoints directly, not frontend token storage |
| Frontend typecheck (tsc) | ✅ Passed | TypeScript cannot catch runtime state-management bugs |
| Frontend build (vite) | ✅ Passed | Vite builds regardless of login flow logic |
| Frontend "served with backend" | ✅ Passed | Only checks `GET /` returns 200, not the post-login redirect |
| Frontend "no placeholders" | ✅ Passed | The login page is real code, not a placeholder |
| Reviewer | ✅ Approved | Reviews each stage independently; no end-to-end auth-flow test exists |

**Gap:** There is **no end-to-end integration test** that exercises the full flow: register → login → store token → access protected page → verify authentication persists.

---

## 4. Recommended Solution

### Immediate Fix (Frontend Agent)
In `LoginPage.tsx`, after `loginAction.run()` succeeds, call the `login()` function from `useAuth()` to persist the token:

```tsx
const { login } = useAuth();
const loginAction = useAction((creds: PostLoginRequest) => api.postLogin(creds));

const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const username = (form.elements.namedItem("username") as HTMLInputElement).value;
    const password = (form.elements.namedItem("password") as HTMLInputElement).value;
    await loginAction.run({ username, password });
    if (loginAction.done && !loginAction.error) {
      login(username, password);   // Store token in AuthContext + localStorage
      navigate("");
    }
};
```

### Architectural Fix (For Future Development)

#### A. Add End-to-End Integration Tests (Reviewer Agent)
The Reviewer agent should be enhanced to run cross-agent integration tests that verify:
1. Register a user via the frontend API client.
2. Log in via the frontend API client.
3. Verify the token is stored (localStorage or memory).
4. Access a protected endpoint (`GET /api/recipes`) with the stored token → expect `200`.
5. Verify that without a token, protected endpoints return `401`.

This catches the exact class of bug seen in this run: backend works, frontend works individually, but the integration between them is broken.

#### B. Cross-Agent State Management (Decision Point)
The user is considering whether the **Reviewer agent** or the **Backend agent** should own cross-agent state management (e.g., ensuring auth tokens flow correctly between frontend and backend).

- **If Reviewer owns it:** The Reviewer adds integration tests that span backend + frontend, catching state-management mismatches before approval.
- **If Backend Agent owns it:** The Backend agent ensures its auth contract (token format, expiration, refresh) is consumable by the frontend, and may generate frontend-side auth helpers or documentation.

**Recommendation:** Discuss and decide before coding. The document below records the decision context.

---

## 5. Decision Context: Reviewer vs Backend Agent for Cross-Agent State Management

The following is a discussion item, not yet implemented:

| Responsibility | Reviewer Agent | Backend Agent |
|----------------|---------------|---------------|
| End-to-end integration tests (login → token store → protected access) | ✅ Natural fit (reviews the whole run) | ⚠️ Possible (backend knows its auth contract) |
| Cross-agent state management (token flow between FE and BE) | ✅ Reviews integration correctness | ⚠️ Can enforce contract compatibility |
| Generating frontend auth hooks/helpers | ❌ Not typical | ✅ Can output auth types/schemas |
| Ensuring backend contract is frontend-consumable | ✅ Verifies conformance | ✅ Owns the contract |

**Open question:** Should cross-agent state management be owned by the Reviewer (as a verification layer) or the Backend Agent (as a production layer)?

If the decision is **Backend Agent**, then the Backend agent should be enhanced to:
- Generate frontend-compatible auth types (already does via `generated.ts`)
- Optionally emit auth middleware examples or integration test skeletons
- Document the exact token flow (issue → store → send → validate)

If the decision is **Reviewer Agent**, then the Reviewer should be enhanced to:
- Run end-to-end integration tests spanning backend + frontend
- Reject runs where login succeeds on the API but the frontend cannot persist/use the token
- Verify cross-agent state consistency (e.g., token format matches between `AuthResponse` and frontend storage)

---

## 6. Metrics from This Run

| Metric | Value |
|--------|-------|
| Total cost | $1.08 |
| Premium (Ultra) cost | $0.699 |
| Premium token cap reached | Yes (forced Slot B for later repairs) |
| Backend stage attempts | 4 (3 rejected, 1 passed) |
| Frontend stage attempts | 3 (2 rejected, 1 passed) |
| Reviewer attempts | 4 (3 rejected, 1 approved) |
| Total model calls | ~30 |
| Time elapsed | ~30 minutes (08:05 → 08:35) |

---

## 7. Summary

The run `run_bb39dd2be623` ultimately produced a verified, working app — but the user experienced a login loop because the frontend never stored the authentication token after a successful API login. This was an **integration gap**, not a backend failure. The agents tested backend and frontend in isolation but never tested the auth token flow across the agent boundary.

**Next steps:** Decide whether cross-agent state management and end-to-end integration tests belong to the Reviewer agent or the Backend agent, then implement accordingly.
