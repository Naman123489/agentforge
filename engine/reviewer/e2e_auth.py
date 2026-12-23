"""End-to-end auth token-flow verification for the Reviewer.

Tests the generated backend's auth API end-to-end using FastAPI's TestClient:

    1. Register a new user via POST <register>
    2. Log in via POST <login> and receive a bearer (+ refresh) token
    3. Access a protected endpoint WITH the token      -> expect 200/201
    4. Access the same protected endpoint WITHOUT token -> expect 401/403
    5. Register -> immediately access protected with token -> 200/201

This is the Reviewer's PRIMARY GATE for cross-agent auth correctness. It catches
the run_bb39dd2be623 class of bug: the backend API works in isolation, but the
auth token flow (issue -> store -> send -> validate) is broken end-to-end.

The frontend's localStorage token-storage behaviour is covered by the companion
prerequisite check `auth_contract` (contract consumability): the Planner must
emit an explicit AuthResponse schema and bearer security scheme so the frontend
knows exactly what shape to consume, and the Backend must generate code that
matches it.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

AUTH_BOOTSTRAP = re.compile(r"^/api/(auth/)?(register|login|signup|sign-up|token)/?$")


def _find_auth_endpoints(spec: dict[str, Any]) -> dict[str, str | None]:
    """Locate register, login, and a protected endpoint in the OpenAPI spec.

    Returns dict with keys: register, login (path strings) and protected
    ("METHOD /path" string). Values are None when not found.
    """
    paths = spec.get("paths") or {}
    if not isinstance(paths, dict):
        return {"register": None, "login": None, "protected": None}

    found: dict[str, str | None] = {"register": None, "login": None, "protected": None}
    global_security = bool(spec.get("security"))

    for path, item in paths.items():
        if not isinstance(path, str) or not isinstance(item, dict):
            continue
        for method, op in item.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete"):
                continue
            if not isinstance(op, dict):
                continue
            m = method.upper()

            # Register: POST on a register/signup path
            if m == "POST" and AUTH_BOOTSTRAP.match(path):
                path_lower = path.lower()
                if "register" in path_lower or "signup" in path_lower or "sign-up" in path_lower:
                    if found["register"] is None:
                        found["register"] = path
                elif "login" in path_lower or path.rstrip("/").endswith("/token"):
                    if found["login"] is None:
                        found["login"] = path

            # Protected: any operation that declares security (or root-level security)
            if found["protected"] is None:
                if op.get("security") or global_security:
                    found["protected"] = f"{m} {path}"

    return found


def _fail(msg: str) -> tuple[bool, str]:
    return False, msg


def run_e2e_auth_flow(workspace: Path, spec: dict[str, Any]) -> tuple[bool, str]:
    """Run the E2E auth token flow against the generated backend.

    Returns (passed, human_readable_message).
    """
    found = _find_auth_endpoints(spec)

    # No auth in the contract -> E2E auth flow is not applicable (passes).
    if found["register"] is None and found["login"] is None and found["protected"] is None:
        return True, "integration_e2e: Not applicable: no auth endpoints in contract."

    if found["register"] is None or found["login"] is None:
        return _fail(
            "integration_e2e: Auth contract incomplete: register="
            f"{found['register']}, login={found['login']}; both are required "
            "for E2E token-flow verification."
        )

    if found["protected"] is None:
        return _fail(
            "integration_e2e: No protected endpoint found to verify "
            "token-based access control."
        )

    # Isolate the backend's database in a temp file so the E2E run does not
    # clobber any other database and is safe to rerun.
    db_fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(db_fd)
    os.environ["AF_DB"] = db_path
    sys.path.insert(0, str(workspace))

    try:
        from fastapi.testclient import TestClient  # noqa: E402
        from backend.app import app  # noqa: E402

        client = TestClient(app)

        unique = "e2e_" + uuid.uuid4().hex[:8]
        email = f"{unique}@example.com"
        password = "e2ePassword123!"

        # ---- Step 1: Register ----
        reg_resp = client.post(
            found["register"],
            json={"username": unique, "email": email, "password": password},
        )
        if reg_resp.status_code not in (200, 201):
            return _fail(
                f"integration_e2e: POST {found['register']} returned "
                f"{reg_resp.status_code} (expected 200/201): "
                f"{reg_resp.text[:300]}"
            )

        # ---- Step 2: Login ----
        login_resp = client.post(
            found["login"],
            json={"username": unique, "password": password},
        )
        if login_resp.status_code != 200:
            return _fail(
                f"integration_e2e: POST {found['login']} returned "
                f"{login_resp.status_code} (expected 200): "
                f"{login_resp.text[:300]}"
            )

        try:
            login_data = login_resp.json()
        except ValueError:
            return _fail(
                f"integration_e2e: Login response is not valid JSON: "
                f"{login_resp.text[:300]}"
            )

        token = login_data.get("token")
        if not token:
            return _fail(
                f"integration_e2e: Login response missing 'token' field. "
                f"Body: {json.dumps(login_data)[:300]}"
            )

        # ---- Step 3: Protected endpoint WITH token -> 200/201 ----
        protected_method, protected_path = found["protected"].split(" ", 1)
        with_token = client.request(
            protected_method,
            protected_path,
            headers={"Authorization": f"Bearer {token}"},
        )
        if with_token.status_code not in (200, 201):
            return _fail(
                f"integration_e2e: {protected_method} {protected_path} WITH token "
                f"returned {with_token.status_code} (expected 200/201): "
                f"{with_token.text[:300]}"
            )

        # ---- Step 4: Protected endpoint WITHOUT token -> 401/403 ----
        without_token = client.request(protected_method, protected_path)
        if without_token.status_code not in (401, 403):
            return _fail(
                f"integration_e2e: {protected_method} {protected_path} WITHOUT token "
                f"returned {without_token.status_code} (expected 401/403): "
                f"{without_token.text[:300]}"
            )

        # ---- Step 5: Register -> immediately access protected with token -> 200 ----
        unique2 = "e2e2_" + uuid.uuid4().hex[:8]
        reg2 = client.post(
            found["register"],
            json={"username": unique2, "email": f"{unique2}@example.com", "password": password},
        )
        if reg2.status_code not in (200, 201):
            return _fail(
                f"integration_e2e: second POST {found['register']} returned "
                f"{reg2.status_code} (expected 200/201): {reg2.text[:300]}"
            )
        login2 = client.post(
            found["login"],
            json={"username": unique2, "password": password},
        )
        if login2.status_code != 200:
            return _fail(
                f"integration_e2e: second POST {found['login']} returned "
                f"{login2.status_code} (expected 200): {login2.text[:300]}"
            )
        token2 = login2.json().get("token")
        immediate = client.request(
            protected_method,
            protected_path,
            headers={"Authorization": f"Bearer {token2}"},
        )
        if immediate.status_code not in (200, 201):
            return _fail(
                f"integration_e2e: immediate protected access after register returned "
                f"{immediate.status_code} (expected 200/201): {immediate.text[:300]}"
            )

        return True, (
            "integration_e2e: E2E auth flow OK — "
            f"register({found['register']})={reg_resp.status_code}, "
            f"login({found['login']})={login_resp.status_code}, "
            f"protected({found['protected']}) with token={with_token.status_code}, "
            f"without token={without_token.status_code}, "
            f"register-immediate={immediate.status_code}"
        )

    except ImportError as e:
        return _fail(
            f"integration_e2e: Could not import backend app or TestClient: {e}"
        )
    except Exception as e:  # noqa: BLE001 — report, don't crash the review
        return _fail(
            f"integration_e2e: E2E auth flow error: {type(e).__name__}: {e}"
        )
    finally:
        sys.path = [p for p in sys.path if p != str(workspace)]
        try:
            os.unlink(db_path)
        except OSError:
            pass
        os.environ.pop("AF_DB", None)
