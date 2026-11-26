"""Safe dynamic testing of a generated backend.

The app is started locally (127.0.0.1, random port) against a throw-away copy of its database, and probed with
harmless canary requests. Nothing is sent to any other host; no payload modifies or deletes data on purpose (canary
strings are inserted only through the app's own create endpoints, into the temporary database).

Probes:
  headers       security response headers on a normal response
  authz         every operation the contract marks protected must answer 401/403 without a token
  sqli          SQL metacharacters in path/query parameters must not cause a 500 or a database error message
  xss           a script canary sent in query parameters must not be reflected unescaped as HTML
  traversal     ../ sequences in path parameters must not return file contents
  errors        malformed JSON must give 4xx without a stack trace
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

from engine.agents.contract import Contract

from ..models import Finding, ToolRun
from ..models import Severity as S
from .base import finding

TOOL = "dynamic_probe"
SQL_ERRORS = re.compile(r"(sqlite3\.|OperationalError|syntax error|SQLSTATE|psycopg|mysql|ORA-\d+|unrecognized token)", re.IGNORECASE)
TRACE = re.compile(r"(Traceback \(most recent call last\)|File \".*\.py\", line \d+)")
XSS_CANARY = "<script>af_canary_7731()</script>"
SQL_CANARY = "1'\")--"  # unbalanced quotes: a syntax error only if the value reaches SQL text
TRAVERSAL = "..%2f..%2f..%2fetc%2fpasswd"
SEC_HEADERS = {"x-content-type-options": S.LOW, "content-security-policy": S.LOW, "x-frame-options": S.LOW,
               "referrer-policy": S.INFO}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _path(e, value: str) -> str:
    p = e.path
    for prm in e.path_params:
        p = p.replace("{" + prm.name + "}", value)
    return re.sub(r"\{[^}]+\}", value, p)


class LocalApp:
    """Start backend.app:app on loopback with a temporary AF_DB; always stopped by close()."""

    def __init__(self, root: Path, module: str = "backend.app:app"):
        self.root, self.module = root, module
        self.tmp = Path(tempfile.mkdtemp(prefix="af_dyn_"))
        self.port = _free_port()
        self.proc: subprocess.Popen | None = None

    def __enter__(self) -> LocalApp:
        db = self.root / "backend" / "app.db"
        if db.exists():
            shutil.copy2(db, self.tmp / "app.db")
        env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME",
                                                                     "USERPROFILE", "PYTHONIOENCODING")}
        env["AF_DB"] = str(self.tmp / "app.db")
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", self.module, "--host", "127.0.0.1", "--port",
                                      str(self.port), "--log-level", "warning"], cwd=self.root, env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("the backend exited during startup")
            try:
                httpx.get(f"{self.base}/openapi.json", timeout=1.0)
                return self
            except httpx.HTTPError:
                time.sleep(0.25)
        raise RuntimeError("the backend did not start within 20s")

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __exit__(self, *exc) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)


def probe(root: Path, contract: Contract, base_url: str | None = None) -> tuple[list[Finding], ToolRun]:
    """Probe a running app at base_url (must be loopback) or start one from the workspace."""
    t0 = time.monotonic()
    if not (root / "backend" / "app.py").is_file() and base_url is None:
        return [], ToolRun(tool=TOOL, executed=False, note="no backend/app.py to run")
    if base_url and not re.match(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?/?$", base_url):
        return [], ToolRun(tool=TOOL, executed=False, note="dynamic probes only target loopback addresses")
    try:
        if base_url:
            out = _run_probes(base_url.rstrip("/"), contract)
        else:
            with LocalApp(root) as app:
                out = _run_probes(app.base, contract)
    except (RuntimeError, OSError) as e:
        return [], ToolRun(tool=TOOL, executed=False, note=f"app did not start: {e}"[:200])
    return out, ToolRun(tool=TOOL, executed=True, findings=len(out), duration_ms=int((time.monotonic() - t0) * 1000),
                        note=f"{len(contract.endpoints)} operations probed on loopback")


def _run_probes(base: str, c: Contract) -> list[Finding]:
    out: list[Finding] = []
    with httpx.Client(base_url=base, timeout=8.0, follow_redirects=False) as cl:
        # headers: one ordinary GET (the first unauthenticated GET without path params, else /openapi.json)
        plain = next((e for e in c.endpoints if e.method.upper() == "GET" and not e.auth and not e.path_params), None)
        r = cl.get(plain.path if plain else "/openapi.json")
        missing = [h for h in SEC_HEADERS if h not in {k.lower() for k in r.headers}]
        if missing:
            out.append(finding("DYN-HEADERS", "Missing security headers", "insecure_config",
                               max((SEC_HEADERS[h] for h in missing), key=lambda s: -s.rank),
                               "Responses lack: " + ", ".join(missing) + ".", TOOL,
                               component=f"GET {plain.path if plain else '/openapi.json'}", evidence=", ".join(missing),
                               confidence="high",
                               remediation="Add a middleware that sets X-Content-Type-Options: nosniff, "
                                           "X-Frame-Options: DENY, Referrer-Policy and a Content-Security-Policy."))
        for e in c.endpoints:
            m = e.method.upper()
            # authz: protected operations without a token
            if e.auth:
                body = {f.name: _sample(f) for f in e.request} if e.has_body else None
                try:
                    rr = cl.request(m, _path(e, "1"), json=body)
                except httpx.HTTPError:
                    continue
                if rr.status_code < 400:
                    out.append(finding("DYN-AUTHZ", f"{m} {e.path} works without authentication", "authz",
                                       S.CRITICAL if m != "GET" else S.HIGH,
                                       f"The contract marks {m} {e.path} as protected, but a request without a token "
                                       f"returned {rr.status_code}.", TOOL, component=f"{m} {e.path}",
                                       evidence=f"HTTP {rr.status_code} without Authorization", confidence="high"))
            # injection canaries in path and query parameters (GET only: no data-changing requests)
            if m != "GET":
                continue
            targets = []
            if e.path_params:
                targets.append(("path", _path(e, "1%27%22)--"), None))
                targets.append(("traversal", _path(e, TRAVERSAL), None))
            if e.query:
                targets.append(("query", _path(e, "1"), {q.name: SQL_CANARY for q in e.query}))
                targets.append(("xss", _path(e, "1"), {q.name: XSS_CANARY for q in e.query}))
            for kind, url, params in targets:
                try:
                    rr = cl.get(url, params=params, headers={"Authorization": "Bearer af-probe-invalid"})
                except httpx.HTTPError:
                    continue
                text = rr.text[:20000]
                if kind in ("path", "query") and (rr.status_code >= 500 or SQL_ERRORS.search(text)):
                    out.append(finding("DYN-SQLI", f"GET {e.path}: SQL metacharacters cause an error", "sqli", S.HIGH,
                                       f"A quote in the {kind} parameter produced HTTP {rr.status_code}"
                                       + (" with a database error message" if SQL_ERRORS.search(text) else "")
                                       + "; this usually means the value reaches SQL unparameterised.", TOOL,
                                       component=f"GET {e.path}", evidence=f"HTTP {rr.status_code}", confidence="medium"))
                if kind == "xss" and XSS_CANARY in text and "html" in rr.headers.get("content-type", ""):
                    out.append(finding("DYN-XSS", f"GET {e.path} reflects HTML unescaped", "xss", S.HIGH,
                                       "A script tag sent in a query parameter came back unescaped in an HTML response.",
                                       TOOL, component=f"GET {e.path}", evidence="canary reflected", confidence="high"))
                if kind == "traversal" and rr.status_code < 400 and re.search(r"root:.*:0:0:", text):
                    out.append(finding("DYN-TRAVERSAL", f"GET {e.path}: path traversal", "path_traversal", S.CRITICAL,
                                       "A ../ sequence in a path parameter returned a system file.", TOOL,
                                       component=f"GET {e.path}", evidence="/etc/passwd content", confidence="high"))
                if TRACE.search(text):
                    out.append(finding("DYN-TRACE", f"GET {e.path} leaks a stack trace", "api", S.MEDIUM,
                                       "An error response contains a Python stack trace.", TOOL,
                                       component=f"GET {e.path}", evidence="Traceback in response", confidence="high"))
        # malformed JSON
        post = next((e for e in c.endpoints if e.method.upper() in ("POST", "PUT", "PATCH") and e.has_body), None)
        if post:
            try:
                rr = cl.request(post.method.upper(), _path(post, "1"), content=b"{not json",
                                headers={"Content-Type": "application/json"})
                if rr.status_code >= 500 or TRACE.search(rr.text[:20000]):
                    out.append(finding("DYN-MALFORMED", f"{post.method.upper()} {post.path}: malformed JSON gives "
                                       f"{rr.status_code}", "api", S.MEDIUM, "Malformed input should be rejected with "
                                       "a 4xx and a short message.", TOOL, component=f"{post.method.upper()} {post.path}",
                                       evidence=f"HTTP {rr.status_code}", confidence="high"))
            except httpx.HTTPError:
                pass
    # one finding per (rule, component)
    uniq: dict[tuple, Finding] = {}
    for f in out:
        uniq.setdefault((f.rule_id, f.component), f)
    return list(uniq.values())


def _sample(f) -> object:
    if f.enum:
        return f.enum[0]
    return {"integer": 1, "number": 1.0, "boolean": True, "array": [], "object": {}}.get(f.type, "af-probe")
