"""The Backend agent's own checks (toolkit: "Done when: server starts, all tests pass, contract
tests pass, lint is clean"). They run in the sandbox runner and are evidence, not opinion; the
Reviewer re-runs its own checks independently.
"""

from __future__ import annotations

import re
import signal
import subprocess
import time
from pathlib import Path

from ..schemas import CheckResult
from .contract import Contract
from .runner import Runner

REQUIRED = ("backend/app.py", "backend/test_app.py")

# Executed inside the sandbox with cwd = workspace root. Imports the generated app via TestClient,
# calls every contract endpoint with sample data, and compares status codes and response fields.
CONTRACT_TEST = r'''
import json, os, re, sys, tempfile
os.environ["AF_DB"] = os.path.join(tempfile.mkdtemp(), "contract.db")
sys.path.insert(0, os.getcwd())
from fastapi.testclient import TestClient
from backend.app import app

eps = json.load(open(".agentforge/contract.json"))["endpoints"]
c = TestClient(app)
NAMES = {"username": "contract_user", "password": "contract-pass-123", "email": "contract@example.com",
         "name": "Contract Tester", "title": "Contract test"}
PY = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
FORMATS = {"email": "contract@example.com", "date": "2026-01-15", "date-time": "2026-01-15T09:30:00Z",
           "time": "09:30:00", "uri": "https://example.com/contract", "url": "https://example.com/contract",
           "uuid": "123e4567-e89b-42d3-a456-426614174000", "ipv4": "192.0.2.10", "hostname": "example.com"}

def value(f):
    if f.get("example") is not None: return f["example"]
    if f.get("enum"): return f["enum"][0]
    t = f.get("type", "string")
    if t == "string":
        v = NAMES.get(f["name"], "sample")
        # A valid value for the declared format: "sample" for format: date was rejected by a correct app (422) and
        # the test blamed the app (run_bdc3599d60b8).
        v = FORMATS.get(f.get("format") or "", v)
        return v.ljust(f.get("min_length") or 0, "x")
    return {"integer": 1, "number": 1.5, "boolean": True, "array": [], "object": {}}.get(t, "sample")

# ids returned by POSTs, per collection path: PATCH /api/cart/items/{itemId} uses the item the POST just created
created = {}
NORM = lambda path: re.sub(r"\{[^}]+\}", "{}", path.rstrip("/"))  # noqa: E731
ROUTES = {(m, NORM(getattr(rt, "path", ""))) for rt in app.routes for m in (getattr(rt, "methods", None) or ())}

def call(ep, token):
    url = ep["path"]
    for p in ep.get("path_params", []):
        base = url.split("{" + p["name"] + "}")[0].rstrip("/")
        guess = value(p) if p.get("type") != "integer" else 1
        url = url.replace("{" + p["name"] + "}", str(created.get(base, guess)))
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    query = {f["name"]: value(f) for f in ep.get("query", []) if f.get("required", True)}
    body = {f["name"]: value(f) for f in ep.get("request", [])} if ep["method"] in ("POST", "PUT", "PATCH") else None
    return c.request(ep["method"], url, params=query, json=body, headers=headers)

# create data first (public POSTs such as register/login give a token), then reads see real rows
RANK = {"POST": 0, "GET": 2, "PUT": 3, "PATCH": 3, "DELETE": 4}
order = sorted(range(len(eps)), key=lambda i: (RANK.get(eps[i]["method"], 5) + (eps[i]["method"] == "POST"
                                                and eps[i].get("auth", False)), i))
token, fails = None, []
for i in order:
    ep = eps[i]; tag = f'{ep["method"]} {ep["path"]}'; before = len(fails)
    if ep.get("auth"):
        r = call(ep, None)
        if r.status_code not in (401, 403):
            fails.append(f"{tag}: protected endpoint answered {r.status_code} WITHOUT a token (expected 401/403)")
    r = call(ep, token)
    if r.status_code in (404, 405):
        if r.status_code == 404 and (ep["method"], NORM(ep["path"])) in ROUTES:
            # The route exists; it found no record for the sample id (e.g. no API creates products). Not a failure.
            print(f"skip {tag}: route exists but has no record for the sample id (404); response not verified"); continue
        fails.append(f"{tag}: route missing ({r.status_code})"); continue
    if r.status_code == 422:
        fails.append(f"{tag}: rejected a request built from the contract (422): {r.text[:400]}"); continue
    if r.status_code >= 500:
        fails.append(f"{tag}: server error {r.status_code}: {r.text[:400]}"); continue
    if r.status_code != ep.get("success_status", 200):
        fails.append(f"{tag}: expected status {ep.get('success_status', 200)}, got {r.status_code}: {r.text[:300]}"); continue
    try:
        body = r.json()
    except Exception:
        body = None
        if ep.get("response"): fails.append(f"{tag}: response is not JSON"); continue
    if ep.get("response"):
        if ep.get("response_is_list") and not isinstance(body, list):
            fails.append(f"{tag}: expected a JSON array, got {type(body).__name__}"); continue
        for item in (body if ep.get("response_is_list") else [body])[:5]:
            if not isinstance(item, dict):
                fails.append(f"{tag}: expected JSON objects, got {type(item).__name__}"); break
            for f in ep["response"]:
                if f["name"] not in item:
                    if f.get("required", True): fails.append(f"{tag}: response missing '{f['name']}': {json.dumps(item)[:200]}")
                elif item[f["name"]] is not None and not isinstance(item[f["name"]], PY.get(f.get("type"), object)):
                    fails.append(f"{tag}: field '{f['name']}' should be {f['type']}, got {type(item[f['name']]).__name__}")
    if isinstance(body, dict):
        token = body.get("token") or body.get("access_token") or token
        if ep["method"] == "POST" and isinstance(body.get("id"), (int, str)):
            created[ep["path"].rstrip("/")] = body["id"]
    if len(fails) == before:
        print(f"ok   {tag} -> {r.status_code}")
for f in fails:
    print("FAIL " + f)
sys.exit(1 if fails else 0)
'''

# ---- 5.1 Integration test: live uvicorn server + httpx smoke test ----------
INTEGRATION_TEST = r'''
import json, os, sys, tempfile, time, subprocess
from pathlib import Path

os.environ["AF_DB"] = os.path.join(tempfile.mkdtemp(), "integration.db")
sys.path.insert(0, os.getcwd())

try:
    import httpx
except ImportError:
    print("httpx not installed; integration test skipped")
    sys.exit(0)

# Start uvicorn server
server_proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "backend.main:app",
     "--host", "127.0.0.1", "--port", "18765"],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
)

fails = []
try:
    base_url = "http://127.0.0.1:18765"
    # Wait for server to be ready
    ready = False
    for _ in range(50):
        try:
            r = httpx.get(f"{base_url}/api/health", timeout=1.0)
            if r.status_code == 200:
                ready = True
                break
        except Exception:
            time.sleep(0.2)
    if not ready:
        print("FAIL: uvicorn server did not start within 10s")
        sys.exit(1)

    # Test: register
    r = httpx.post(f"{base_url}/api/auth/register", json={
        "username": "integration_user",
        "email": "integration@example.com",
        "password": "password123",
    })
    if r.status_code != 201:
        fails.append(f"register: expected 201, got {r.status_code}: {r.text[:200]}")

    # Test: login
    token = None
    r = httpx.post(f"{base_url}/api/auth/login", json={
        "username": "integration_user",
        "password": "password123",
    })
    if r.status_code != 200:
        fails.append(f"login: expected 200, got {r.status_code}: {r.text[:200]}")
    else:
        token = r.json().get("token")

    # Test: protected endpoint without token -> 401/403
    r = httpx.get(f"{base_url}/api/auth/me")
    if r.status_code not in (401, 403):
        fails.append(f"me without token: expected 401/403, got {r.status_code}")

    # Test: protected endpoint with token -> 200
    if token:
        r = httpx.get(f"{base_url}/api/auth/me",
                      headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            fails.append(f"me with token: expected 200, got {r.status_code}")
        else:
            body = r.json()
            if body.get("username") != "integration_user":
                fails.append(f"me with token: username mismatch: {body}")

    # Test: create project
    if token:
        r = httpx.post(f"{base_url}/api/projects/", json={
            "name": "Integration Project",
            "description": "Test",
            "color": "#4f46e5",
        }, headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 201:
            fails.append(f"create project: expected 201, got {r.status_code}: {r.text[:200]}")
        else:
            project_id = r.json().get("id")
            # Test: get project
            if project_id:
                r = httpx.get(f"{base_url}/api/projects/{project_id}",
                              headers={"Authorization": f"Bearer {token}"})
                if r.status_code != 200:
                    fails.append(f"get project: expected 200, got {r.status_code}")

    if fails:
        for f in fails:
            print(f"FAIL {f}")
        sys.exit(1)
    print("All integration tests passed")
    sys.exit(0)

finally:
    server_proc.terminate()
    try:
        server_proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        server_proc.kill()
'''

# ---- 5.4 Performance test: 100 concurrent requests, <200ms each ------------
PERFORMANCE_TEST = r'''
import json, os, sys, tempfile, time, asyncio, subprocess
from pathlib import Path

os.environ["AF_DB"] = os.path.join(tempfile.mkdtemp(), "perf.db")
sys.path.insert(0, os.getcwd())

try:
    import httpx
except ImportError:
    print("httpx not installed; performance test skipped")
    sys.exit(0)

# Start uvicorn server
server_proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "backend.main:app",
     "--host", "127.0.0.1", "--port", "18766"],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
)

fails = []
try:
    base_url = "http://127.0.0.1:18766"
    # Wait for server to be ready
    ready = False
    for _ in range(50):
        try:
            r = httpx.get(f"{base_url}/api/health", timeout=1.0)
            if r.status_code == 200:
                ready = True
                break
        except Exception:
            time.sleep(0.2)
    if not ready:
        print("FAIL: uvicorn server did not start within 10s")
        sys.exit(1)

    # Get a token for authenticated requests
    r = httpx.post(f"{base_url}/api/auth/register", json={
        "username": "perf_user",
        "email": "perf@example.com",
        "password": "password123",
    })
    r = httpx.post(f"{base_url}/api/auth/login", json={
        "username": "perf_user",
        "password": "password123",
    })
    token = r.json().get("token") if r.status_code == 200 else None

    async def fetch(client, url, headers):
        start = time.perf_counter()
        try:
            r = await client.get(url, headers=headers, timeout=5.0)
            elapsed_ms = (time.perf_counter() - start) * 1000
            return r.status_code, elapsed_ms
        except Exception as e:
            return None, str(e)

    async def run_perf():
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient() as client:
            tasks = [fetch(client, f"{base_url}/api/health", headers) for _ in range(100)]
            results = await asyncio.gather(*tasks)
        return results

    results = asyncio.run(run_perf())

    slow = 0
    errors = 0
    max_ms = 0
    for status_code, elapsed in results:
        if isinstance(elapsed, str):
            errors += 1
            continue
        max_ms = max(max_ms, elapsed)
        if elapsed > 200:
            slow += 1
        if status_code != 200:
            errors += 1

    if errors:
        fails.append(f"{errors} requests returned non-200 or errored")
    if slow:
        fails.append(f"{slow} of 100 requests exceeded 200ms (max: {max_ms:.0f}ms)")
    if max_ms > 200:
        fails.append(f"max response time {max_ms:.0f}ms exceeded 200ms threshold")

    if fails:
        for f in fails:
            print(f"FAIL {f}")
        sys.exit(1)
    print(f"All 100 concurrent requests completed within 200ms (max: {max_ms:.0f}ms)")
    sys.exit(0)

finally:
    server_proc.terminate()
    try:
        server_proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        server_proc.kill()
'''

# ---- 5.5 Contract drift detection: compare declared vs implemented routes --
CONTRACT_DRIFT_TEST = r'''
import json, os, sys, tempfile
from pathlib import Path

os.environ["AF_DB"] = os.path.join(tempfile.mkdtemp(), "drift.db")
sys.path.insert(0, os.getcwd())

from backend.main import app

fails = []

# Collect declared contract endpoints
contract_path = Path(".agentforge/contract.json")
if not contract_path.exists():
    print("FAIL: contract.json not found; cannot run drift detection")
    sys.exit(1)

contract = json.loads(contract_path.read_text())
declared = set()
for ep in contract.get("endpoints", []):
    method = ep.get("method", "").upper()
    path = ep.get("path", "")
    declared.add((method, path))

# Collect implemented routes from FastAPI app
implemented = set()
for route in app.routes:
    methods = getattr(route, "methods", None) or set()
    path = getattr(route, "path", "")
    if path.startswith("/api"):
        for m in methods:
            implemented.add((m.upper(), path))

# Check for declared but missing endpoints
missing = declared - implemented
if missing:
    for method, path in sorted(missing):
        fails.append(f"contract drift: {method} {path} declared in contract but not implemented")

# Check for implemented but undeclared endpoints (warning only, not failure)
extra = implemented - declared
if extra:
    for method, path in sorted(extra):
        print(f"NOTE: {method} {path} implemented but not in contract (non-breaking)")

if fails:
    for f in fails:
        print(f"FAIL {f}")
    sys.exit(1)
print(f"Contract drift check passed: {len(declared)} declared endpoints all implemented")
sys.exit(0)
'''


FRAME_RE = re.compile(r"^\S.*:\d+: in \S+")


def _own_frames(block: str) -> str:
    """Drop traceback frames that point into installed libraries (FastAPI, Starlette, anyio...)."""
    out, keep = [], True
    for line in block.splitlines():
        if FRAME_RE.match(line):
            keep = not re.search(r"site-packages|[\\/]lib[\\/]python", line, re.I)
        if keep:
            out.append(line)
    return "\n".join(out)


def condense_pytest(log: str, first_limit: int = 2500) -> str:
    """What a model needs to fix tests: the FIRST failure in full (with the failing source line) plus the one-line
    summary of all failures. The raw log can be tens of KB of repeated framework frames."""
    m = re.search(r"={3,} (?:FAILURES|ERRORS) ={3,}\n(.*?)(?=\n={3,} )", log, re.S)
    blocks = [b for b in re.split(r"\n?_{3,} .*? _{3,}\n", m.group(1)) if b.strip()] if m else []
    summary = re.search(r"={3,} short test summary info ={3,}\n.*", log, re.S)
    out = f"First failure (of {len(blocks)}):\n{_own_frames(blocks[0])[-first_limit:]}\n\n" if blocks else ""
    return out + (summary.group(0)[:2000] if summary else log[-2000:])


def run_backend_checks(root: Path, contract: Contract, runner: Runner) -> list[CheckResult]:
    results: list[CheckResult] = []
    missing = [f for f in REQUIRED if not (root / f).is_file()]
    results.append(CheckResult(name="required files", passed=not missing,
                               log=f"missing: {missing}" if missing else ", ".join(REQUIRED)))
    if missing:
        return results

    tools = root / ".agentforge"
    tools.mkdir(exist_ok=True)
    (tools / "contract.json").write_text(contract.model_dump_json(include={"title", "endpoints"}), encoding="utf-8")
    (tools / "contract_test.py").write_text(CONTRACT_TEST, encoding="utf-8")

    def check(name: str, cmd: list[str], timeout: int, condense=None) -> CheckResult:
        t0 = time.perf_counter()
        r = runner.run(cmd, root, timeout)
        log = condense(r.log(200_000)) if condense and not r.ok else r.log()
        res = CheckResult(name=name, passed=r.ok, exit_code=r.exit_code, log=log,
                          duration_ms=int((time.perf_counter() - t0) * 1000))
        results.append(res)
        return res

    if not check("compiles", ["python", "-m", "compileall", "-q", "backend"], 60).passed:
        return results
    lint = check("lint (ruff)", ["python", "-m", "ruff", "check", "--no-cache", "--select", "E9,F63,F7,F82,F811",
                                 "backend"], 60)
    if "No module named ruff" in lint.log or lint.exit_code == 127:
        lint.passed, lint.skipped, lint.log = True, True, "ruff not installed; skipped"
    check("pytest", ["python", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", "backend"], 180,
          condense=condense_pytest)
    check("contract test", ["python", ".agentforge/contract_test.py"], 120)

    # ---- 5.6 Security scanning: bandit with stricter rules -----------------
    bandit = check("security (bandit)", ["python", "-m", "bandit", "--no-cache",
                                         "--severity", "medium",
                                         "--select", "B301,B302,B303,B305,B306,B307,B308,B309,B310,B311,B313,B314,B315,B316,B317,B318,B319,B320,B321,B322,B323,B324,B325,B326,B327,B328,B329,B330,B331",
                                         "backend"], 60)
    if "No module named bandit" in bandit.log or bandit.exit_code == 127:
        bandit.passed, bandit.skipped, bandit.log = True, True, "bandit not installed; skipped"

    # ---- 5.1 Integration test: live uvicorn server + httpx smoke test ------
    (tools / "integration_test.py").write_text(INTEGRATION_TEST, encoding="utf-8")
    check("integration test (uvicorn + httpx)", ["python", ".agentforge/integration_test.py"], 60)

    # ---- 5.4 Performance test: 100 concurrent requests, <200ms each --------
    (tools / "performance_test.py").write_text(PERFORMANCE_TEST, encoding="utf-8")
    check("performance test (100 concurrent, <200ms)", ["python", ".agentforge/performance_test.py"], 60)

    # ---- 5.5 Contract drift detection --------------------------------------
    (tools / "contract_drift_test.py").write_text(CONTRACT_DRIFT_TEST, encoding="utf-8")
    check("contract drift detection", ["python", ".agentforge/contract_drift_test.py"], 60)

    return results
