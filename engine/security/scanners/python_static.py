"""Python static analysis: AST rules (taint-lite: request-derived names reaching sinks) plus bandit when installed."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ..models import Finding, ToolRun
from ..models import Severity as S
from .base import finding, iter_files, read_text, rel, snippet

TOOL = "python_ast"
SQL_WORDS = ("select ", "insert ", "update ", "delete ", "drop ", "create ", "alter ", " where ", "from ")
HTTP_CALLS = {"get", "post", "put", "delete", "patch", "request", "urlopen", "head"}
HTTP_MODULES = {"requests", "httpx", "urllib", "aiohttp", "urllib.request", "client", "session"}


def _is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py") or "/tests/" in f"/{path}" or name == "conftest.py"


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _is_dynamic_str(node: ast.AST) -> bool:
    """f-string with values, `%` formatting, `+` concatenation, or .format() on a string."""
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(v, ast.FormattedValue) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        return any(isinstance(x, (ast.Constant, ast.JoinedStr)) and (not isinstance(x, ast.Constant) or isinstance(x.value, str))
                   for x in (node.left, node.right)) and not (isinstance(node.left, ast.Constant) and isinstance(node.right, ast.Constant))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return True
    return False


def _string_text(node: ast.AST) -> str:
    parts = []
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            parts.append(n.value)
    return " ".join(parts).lower()


def _params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    a = fn.args
    return {x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs]} - {"self", "cls"}


def _route_info(fn) -> tuple[str, str] | None:
    """(METHOD, path) for FastAPI/Flask-style decorators: @app.get("/x"), @router.post("/x"), @app.route(...)."""
    for d in fn.decorator_list:
        if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.args:
            m = d.func.attr.lower()
            path = d.args[0].value if isinstance(d.args[0], ast.Constant) else None
            if m in ("get", "post", "put", "patch", "delete") and isinstance(path, str):
                return m.upper(), path
            if m == "route" and isinstance(path, str):
                return "ROUTE", path
    return None


def _has_auth_dependency(fn) -> bool:
    """A parameter defaulting to Depends(<something auth-like>) or Security(...), or a dependencies= decorator arg."""
    a = fn.args
    defaults = [*a.defaults, *[d for d in a.kw_defaults if d is not None]]
    for d in defaults:
        if isinstance(d, ast.Call) and _dotted(d.func).split(".")[-1] in ("Depends", "Security"):
            inner = _dotted(d.args[0]) if d.args else ""
            if any(k in inner.lower() for k in ("user", "auth", "token", "current", "verify", "require", "session")):
                return True
            if _dotted(d.func).endswith("Security"):
                return True
    for dec in fn.decorator_list:
        if isinstance(dec, ast.Call):
            for kw in dec.keywords:
                if kw.arg == "dependencies":
                    return True
    # Annotated[User, Depends(current_user)]
    for arg in [*a.args, *a.kwonlyargs]:
        if arg.annotation is not None and "Depends" in ast.dump(arg.annotation) and \
                any(k in ast.dump(arg.annotation).lower() for k in ("user", "auth", "token", "current")):
            return True
    return False


class _Visitor(ast.NodeVisitor):
    def __init__(self, path: str, lines: list[str], protected_ops: set[tuple[str, str]] | None):
        self.path, self.lines, self.protected = path, lines, protected_ops
        self.out: list[Finding] = []
        self.fn_stack: list = []

    def add(self, node: ast.AST, rid: str, name: str, cat: str, sev: S, why: str, conf: str = "medium") -> None:
        ln = getattr(node, "lineno", None)
        ev = snippet(self.lines[ln - 1]) if ln and ln <= len(self.lines) else None
        self.out.append(finding(rid, name, cat, sev, why, TOOL, file=self.path, line=ln, evidence=ev, confidence=conf))

    def _tainted(self) -> set[str]:
        return _params(self.fn_stack[-1]) if self.fn_stack else set()

    def _uses(self, node: ast.AST, names: set[str]) -> bool:
        return any(isinstance(n, ast.Name) and n.id in names for n in ast.walk(node)) or \
            any(isinstance(n, ast.Attribute) and _dotted(n).startswith(("request.", "req.")) for n in ast.walk(node))

    def visit_FunctionDef(self, node):
        self._check_route(node)
        self.fn_stack.append(node)
        self.generic_visit(node)
        self.fn_stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def _check_route(self, fn) -> None:
        info = _route_info(fn)
        if not info or self.protected is None:
            return
        method, path = info
        if (method, path) in self.protected and not _has_auth_dependency(fn):
            self.add(fn, "PY-AUTHZ-MISSING", f"{method} {path} has no authentication", "authz", S.HIGH,
                     f"The API contract marks {method} {path} as protected (security: bearer) but the handler declares "
                     "no authentication dependency, so anyone can call it.", "high")

    def visit_Call(self, node: ast.Call):
        name = _dotted(node.func)
        short = name.split(".")[-1]
        args = node.args
        tainted = self._tainted()
        # SQL injection: execute(<dynamic string>) whose text looks like SQL
        if short in ("execute", "executemany", "executescript", "raw", "text") and args:
            a0 = args[0]
            if _is_dynamic_str(a0) and any(w in _string_text(a0) + " " for w in SQL_WORDS):
                self.add(node, "PY-SQLI", "SQL built with string formatting", "sqli", S.HIGH,
                         "The SQL text is built with an f-string, % or + instead of placeholders; any value that "
                         "comes from a request can change the query.", "high" if self._uses(a0, tainted) else "medium")
        # command injection
        if name in ("os.system", "os.popen") and args and not isinstance(args[0], ast.Constant):
            self.add(node, "PY-CMD-OS", f"{name} with a dynamic command", "command_injection", S.HIGH,
                     "A shell command is built at runtime.", "high" if self._uses(args[0], tainted) else "medium")
        if name.startswith("subprocess.") and any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value
                                                  for k in node.keywords):
            dyn = bool(args) and not isinstance(args[0], ast.Constant)
            self.add(node, "PY-CMD-SHELL", "subprocess with shell=True", "command_injection",
                     S.HIGH if dyn else S.LOW, "The command runs through a shell; metacharacters in any part of it "
                     "are interpreted.", "high" if dyn and self._uses(args[0], tainted) else "medium")
        if short in ("eval", "exec") and name in ("eval", "exec") and args and not isinstance(args[0], ast.Constant):
            self.add(node, "PY-EVAL", f"{short}() on dynamic data", "command_injection", S.HIGH,
                     "A string is executed as Python code.", "high" if self._uses(args[0], tainted) else "medium")
        # unsafe deserialisation
        if name in ("pickle.loads", "pickle.load", "marshal.loads", "dill.loads"):
            self.add(node, "PY-PICKLE", f"{name}", "api", S.HIGH, "Unpickling untrusted data executes code.")
        if name in ("yaml.load",) and not any(k.arg == "Loader" and "Safe" in _dotted(k.value) for k in node.keywords):
            self.add(node, "PY-YAML", "yaml.load without SafeLoader", "api", S.MEDIUM,
                     "yaml.load with the default loader can construct arbitrary objects.")
        # path traversal: open()/FileResponse/Path() with a request-derived argument
        if short in ("open", "FileResponse", "send_file", "send_from_directory") and args and \
                self._uses(args[0], tainted) and not isinstance(args[0], ast.Constant):
            self.add(node, "PY-PATH", f"{short}() with a request-derived path", "path_traversal", S.HIGH,
                     "A path taken from the request is opened without checking that it stays inside a base folder.",
                     "medium")
        # SSRF: HTTP client call whose URL comes from the request
        mod = name.rsplit(".", 1)[0] if "." in name else ""
        if short in HTTP_CALLS and (mod in HTTP_MODULES or mod.endswith(("client", "session"))) and args and \
                self._uses(args[0], tainted) and not isinstance(args[0], ast.Constant):
            self.add(node, "PY-SSRF", f"{name}() to a request-controlled URL", "ssrf", S.HIGH,
                     "The server fetches a URL chosen by the caller (internal services, cloud metadata).")
        # file upload saved under the client's file name
        if short in ("open", "save", "write_bytes") and args and any(
                isinstance(n, ast.Attribute) and n.attr == "filename" for n in ast.walk(args[0])):
            self.add(node, "PY-UPLOAD-NAME", "Upload stored under the client's file name", "file_upload", S.HIGH,
                     "UploadFile.filename is attacker-controlled (`../../app.py`, `shell.php`).")
        # weak randomness for tokens
        if name in ("random.random", "random.randint", "random.choice", "random.choices") and self.fn_stack and \
                any(k in self.fn_stack[-1].name.lower() for k in ("token", "secret", "password", "session", "key")):
            self.add(node, "PY-WEAK-RANDOM", "Predictable randomness for a secret", "authn", S.MEDIUM,
                     "The random module is not cryptographically secure; use secrets.")
        self.generic_visit(node)


def _ast_scan(root: Path, protected: set[tuple[str, str]] | None) -> list[Finding]:
    out: list[Finding] = []
    for p in iter_files(root):
        if p.suffix != ".py":
            continue
        r = rel(p, root)
        if _is_test(r):
            continue
        text = read_text(p)
        if text is None:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        v = _Visitor(r, text.splitlines(), protected)
        v.visit(tree)
        out.extend(v.out)
    return out


BANDIT_MAP = {  # bandit test id -> (category, our severity floor)
    "B602": "command_injection", "B603": "command_injection", "B604": "command_injection", "B605": "command_injection",
    "B607": "command_injection", "B608": "sqli", "B301": "api", "B403": "api", "B506": "api", "B105": "secrets",
    "B106": "secrets", "B107": "secrets", "B201": "insecure_config", "B104": "insecure_config", "B501": "insecure_config",
    "B324": "authn", "B303": "authn", "B311": "authn", "B310": "ssrf", "B113": "api", "B102": "command_injection",
    "B307": "command_injection", "B701": "xss", "B702": "xss", "B703": "xss",
}
BANDIT_SEV = {"HIGH": S.HIGH, "MEDIUM": S.MEDIUM, "LOW": S.LOW}


def _bandit(root: Path) -> tuple[list[Finding], ToolRun]:
    t0 = time.monotonic()
    import importlib.util
    if not (shutil.which("bandit") or importlib.util.find_spec("bandit")):
        return [], ToolRun(tool="bandit", executed=False, note="bandit is not installed")
    files = [rel(p, root) for p in iter_files(root) if p.suffix == ".py" and not _is_test(rel(p, root))]
    if not files:
        return [], ToolRun(tool="bandit", executed=True, note="no Python application files")
    try:
        r = subprocess.run([sys.executable, "-m", "bandit", "-q", "-f", "json", *files], cwd=root,
                           capture_output=True, text=True, timeout=180)
        data = json.loads(r.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as e:
        return [], ToolRun(tool="bandit", executed=False, note=f"bandit failed: {e}"[:200])
    out = []
    for it in data.get("results", []):
        tid = it.get("test_id", "")
        cat = BANDIT_MAP.get(tid, "insecure_config")
        out.append(finding(f"BANDIT-{tid}", f"{it.get('test_name', tid)} ({tid})", cat,
                           BANDIT_SEV.get(it.get("issue_severity", "LOW"), S.LOW), it.get("issue_text", ""), "bandit",
                           file=str(it.get("filename", "")).replace("\\", "/").lstrip("./"), line=it.get("line_number"),
                           evidence=snippet((it.get("code") or "").strip().splitlines()[0] if it.get("code") else ""),
                           confidence={"HIGH": "high", "MEDIUM": "medium"}.get(it.get("issue_confidence"), "low")))
    return out, ToolRun(tool="bandit", executed=True, findings=len(out), duration_ms=int((time.monotonic() - t0) * 1000))


def scan(root: Path, protected_ops: set[tuple[str, str]] | None = None) -> tuple[list[Finding], list[ToolRun]]:
    t0 = time.monotonic()
    ast_findings = _ast_scan(root, protected_ops)
    runs = [ToolRun(tool=TOOL, executed=True, findings=len(ast_findings), duration_ms=int((time.monotonic() - t0) * 1000))]
    b, brun = _bandit(root)
    runs.append(brun)
    # bandit and the AST rules overlap on SQL/shell/eval: keep the AST finding when both hit the same line
    seen = {(f.file, f.line, f.category) for f in ast_findings}
    return ast_findings + [f for f in b if (f.file, f.line, f.category) not in seen], runs
