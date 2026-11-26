"""AgentForge execution service: filesystem, terminal, processes and git for the local agent runtime.

Runs on the execution machine (the DGX Spark, or any host), separate from the AgentForge server:

    AGENTFORGE_LOCAL_WORKSPACE=~/agentforge-ws python -m exec_service          # binds 127.0.0.1:8765

Security model (docs/EXEC_SERVICE_SECURITY.md): bearer token, loopback bind by default, every path jailed to
one workspace under AGENTFORGE_LOCAL_WORKSPACE, destructive actions held for user approval, timeouts, scrubbed
child environment, secret redaction, and an append-only audit log of every request.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hmac
import os
import platform
import re
import shutil
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import policy
from .proc import Executor, ProcessManager, build_argv, child_env, read_tail
from .support import (
    Approvals,
    AuditLog,
    ExecConfig,
    Redactor,
    load_or_create_token,
    request_fingerprint,
)

VERSION = "0.1.0"
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", "dist", "build", ".next",
             ".ruff_cache", ".mypy_cache", ".agentforge"}
MAX_BODY = 8_000_000


class ExecError(Exception):
    def __init__(self, status: int, error: str, message: str, **extra):
        super().__init__(message)
        self.status, self.error, self.message, self.extra = status, error, message, extra


# ---- request models ---------------------------------------------------------------------------------------
class WorkspaceCreate(BaseModel):
    name: str
    git_init: bool = True


class WriteFile(BaseModel):
    path: str
    content: str
    create_dirs: bool = True
    approval_id: str | None = None


class EditOp(BaseModel):
    old: str = Field(min_length=1)
    new: str
    replace_all: bool = False


class EditFile(BaseModel):
    path: str
    edits: list[EditOp] = Field(min_length=1, max_length=50)


class SearchReq(BaseModel):
    pattern: str = Field(min_length=1, max_length=500)
    regex: bool = False
    glob: str | None = None
    max_results: int = Field(100, ge=1, le=1000)
    case_sensitive: bool = True


class MoveReq(BaseModel):
    src: str
    dst: str
    approval_id: str | None = None


class ExecReq(BaseModel):
    argv: list[str] | None = None
    shell: str | None = Field(None, max_length=20_000)
    cwd: str = "."
    timeout_s: float | None = Field(None, gt=0)
    env: dict[str, str] = Field(default_factory=dict)
    stdin: str | None = Field(None, max_length=1_000_000)
    approval_id: str | None = None
    exec_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class ProcessReq(BaseModel):
    argv: list[str] | None = None
    shell: str | None = Field(None, max_length=20_000)
    cwd: str = "."
    env: dict[str, str] = Field(default_factory=dict)
    approval_id: str | None = None


class HttpCheck(BaseModel):
    port: int = Field(ge=1, le=65535)
    path: str = Field("/", pattern=r"^/[^\s]*$", max_length=2000)
    timeout_s: float = Field(10, gt=0, le=60)


class Decision(BaseModel):
    decision: Literal["approve", "deny"]


ENV_KEY = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
BLOCKED_ENV = {"PATH", "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "PYTHONPATH", "NODE_OPTIONS",
               "COMSPEC", "SYSTEMROOT"}


def create_app(cfg: ExecConfig | None = None, token: str | None = None) -> FastAPI:
    cfg = cfg or ExecConfig.from_env()
    cfg.prepare()
    token = token or load_or_create_token(cfg.state_dir)
    redact = Redactor(extra=[token])
    audit = AuditLog(cfg.state_dir / "audit.jsonl", redact)
    approvals = Approvals(cfg.approval_ttl_s)
    executor = Executor(cfg.max_concurrent, cfg.max_output_chars)
    procs = ProcessManager(cfg.state_dir / "proc")

    @asynccontextmanager
    async def lifespan(_app):
        audit.write(event="service_started", host=cfg.host, port=cfg.port, workspace_root=str(cfg.workspace_root))
        yield
        procs.stop_all()
        audit.write(event="service_stopped")

    app = FastAPI(title="AgentForge Execution Service", version=VERSION, lifespan=lifespan)
    app.state.cfg, app.state.approvals, app.state.audit = cfg, approvals, audit

    @app.exception_handler(ExecError)
    async def _err(request: Request, e: ExecError):
        return JSONResponse({"error": e.error, "message": redact(e.message), **e.extra}, status_code=e.status)

    @app.exception_handler(RequestValidationError)
    async def _val(request: Request, e: RequestValidationError):
        return JSONResponse({"error": "validation_error", "message": "invalid request",
                             "issues": [{"path": list(x["loc"]), "message": x["msg"]} for x in e.errors()]}, status_code=422)

    @app.middleware("http")
    async def _guard(request: Request, call_next):
        t0 = time.monotonic()
        if request.url.path != "/v1/health":
            got = request.headers.get("authorization", "")
            if not hmac.compare_digest(got.encode(), f"Bearer {token}".encode()):
                audit.write(event="auth_failed", path=request.url.path, client=request.client.host if request.client else None)
                return JSONResponse({"error": "unauthorized", "message": "missing or invalid bearer token"}, status_code=401)
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return JSONResponse({"error": "too_large", "message": f"request body over {MAX_BODY} bytes"}, status_code=413)
        resp = await call_next(request)
        if request.method != "GET" or request.url.path.endswith(("/file", "/tree")):
            audit.write(event="request", method=request.method, path=request.url.path, status=resp.status_code,
                        ms=round((time.monotonic() - t0) * 1000))
        return resp

    # ---- helpers ------------------------------------------------------------------------------------------
    def ws_root(name: str, create: bool = False) -> Path:
        try:
            policy.check_workspace_name(name)
        except policy.PathViolation as e:
            raise ExecError(400, "invalid_workspace", str(e)) from None
        p = cfg.workspace_root / name
        if not create and not p.is_dir():
            raise ExecError(404, "workspace_not_found", f"workspace {name!r} does not exist")
        return p

    def jail(root: Path, rel: str, must_exist: bool = False) -> Path:
        try:
            return policy.resolve_in_workspace(root, rel, must_exist=must_exist)
        except policy.PathViolation as e:
            audit.write(event="path_violation", workspace=root.name, path=rel, reason=str(e))
            raise ExecError(403, "path_outside_workspace", str(e)) from None
        except FileNotFoundError:
            raise ExecError(404, "not_found", f"{rel} does not exist") from None

    def need_approval(ws: str, action: str, summary: str, reasons: list[str], approval_id: str | None, **fp) -> None:
        """Raise 409 approval_required unless `approval_id` is an approved approval for exactly this request."""
        if not reasons:
            return
        fingerprint = request_fingerprint(ws=ws, action=action, **fp)
        if approvals.consume(approval_id, fingerprint):
            audit.write(event="approval_used", workspace=ws, action=action, approval_id=approval_id, summary=summary)
            return
        a = approvals.request(ws, action, summary, reasons, fingerprint)
        audit.write(event="approval_requested", workspace=ws, action=action, approval_id=a.id, reasons=reasons,
                    summary=summary)
        raise ExecError(409, "approval_required", f"needs user approval: {'; '.join(reasons)}", approval=a.public())

    def clean_env(env: dict[str, str]) -> dict[str, str]:
        bad = [k for k in env if not ENV_KEY.match(k) or k in BLOCKED_ENV]
        if bad:
            raise ExecError(400, "invalid_env", f"environment variables not allowed: {bad}")
        return child_env(env)

    def timeout_of(t: float | None) -> float:
        return min(t or cfg.default_timeout_s, cfg.max_timeout_s)

    # ---- health / workspaces ------------------------------------------------------------------------------
    @app.get("/v1/health")
    def health():
        du = shutil.disk_usage(cfg.workspace_root)
        return {"status": "ok", "service": "agentforge-exec", "version": VERSION, "machine": cfg.machine_name,
                "os": f"{platform.system()} {platform.release()}", "arch": platform.machine(),
                "python": platform.python_version(), "free_disk_gb": round(du.free / 1e9, 1),
                "tools": {t: bool(shutil.which(t)) for t in ("git", "python3", "python", "pip3", "pip", "node", "npm",
                                                             "docker", "nvidia-smi")}}

    @app.get("/v1/workspaces")
    def list_workspaces():
        items = []
        for d in sorted(cfg.workspace_root.iterdir()) if cfg.workspace_root.exists() else []:
            if d.is_dir() and policy.WORKSPACE_NAME.fullmatch(d.name):
                items.append({"name": d.name, "git": (d / ".git").is_dir(), "modified": d.stat().st_mtime})
        return {"root_name": cfg.workspace_root.name, "workspaces": items}

    @app.post("/v1/workspaces", status_code=201)
    def create_workspace(body: WorkspaceCreate):
        root = ws_root(body.name, create=True)
        if root.exists():
            raise ExecError(409, "exists", f"workspace {body.name!r} already exists")
        root.mkdir(parents=True)
        if body.git_init and shutil.which("git"):
            subprocess.run(["git", "init", "-q"], cwd=root, capture_output=True, timeout=30, env=child_env())
        audit.write(event="workspace_created", workspace=body.name)
        return {"name": body.name, "git": (root / ".git").is_dir()}

    # ---- filesystem ---------------------------------------------------------------------------------------
    @app.get("/v1/ws/{ws}/tree")
    def tree(ws: str, path: str = ".", depth: int = 3, include_hidden: bool = False):
        root = ws_root(ws)
        base = jail(root, path, must_exist=True)
        depth = max(1, min(depth, 8))
        out: list[dict] = []
        limit = 2000

        def walk(d: Path, level: int):
            try:
                entries = sorted(d.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return
            for p in entries:
                if len(out) >= limit:
                    return
                if (p.name in SKIP_DIRS and p.is_dir()) or (p.name.startswith(".") and not include_hidden and p.name != ".gitignore"):
                    if p.is_dir():
                        out.append({"path": policy.rel_to(root, p), "type": "dir", "skipped": True})
                    continue
                if p.is_symlink() and not p.resolve().is_relative_to(root.resolve()):
                    continue
                is_dir = p.is_dir()
                out.append({"path": policy.rel_to(root, p), "type": "dir" if is_dir else "file",
                            **({} if is_dir else {"size": p.stat().st_size})})
                if is_dir and level < depth:
                    walk(p, level + 1)

        walk(base, 1)
        return {"workspace": ws, "path": policy.rel_to(root, base), "entries": out, "truncated": len(out) >= limit}

    @app.get("/v1/ws/{ws}/file")
    def read_file(ws: str, path: str, offset: int = 0, limit: int = 2000):
        root = ws_root(ws)
        f = jail(root, path, must_exist=True)
        if not f.is_file():
            raise ExecError(400, "not_a_file", f"{path} is a directory")
        size = f.stat().st_size
        if size > cfg.max_file_bytes:
            raise ExecError(413, "too_large", f"{path} is {size} bytes (limit {cfg.max_file_bytes})")
        data = f.read_bytes()
        if b"\x00" in data[:8000]:
            return {"path": path, "binary": True, "size": size, "content": None}
        lines = data.decode("utf-8", errors="replace").splitlines(keepends=True)
        offset, limit = max(0, offset), max(1, min(limit, 20_000))
        return {"path": policy.rel_to(root, f), "binary": False, "size": size, "total_lines": len(lines),
                "offset": offset, "content": redact("".join(lines[offset:offset + limit])),
                "truncated": offset + limit < len(lines)}

    @app.put("/v1/ws/{ws}/file")
    def write_file(ws: str, body: WriteFile):
        root = ws_root(ws)
        f = jail(root, body.path)
        rel = policy.rel_to(root, f)
        if len(body.content.encode()) > cfg.max_file_bytes:
            raise ExecError(413, "too_large", "content over the file size limit")
        need_approval(ws, "write", f"write {rel}", policy.classify_file_write(rel), body.approval_id, path=rel,
                      content_sha=request_fingerprint(c=body.content))
        if f.is_dir():
            raise ExecError(400, "is_directory", f"{rel} is a directory")
        if not f.parent.exists():
            if not body.create_dirs:
                raise ExecError(404, "not_found", f"parent directory of {rel} does not exist")
            f.parent.mkdir(parents=True, exist_ok=True)
        existed = f.exists()
        f.write_text(body.content, encoding="utf-8", newline="")
        return {"path": rel, "created": not existed, "bytes": len(body.content.encode())}

    @app.post("/v1/ws/{ws}/edit")
    def edit_file(ws: str, body: EditFile):
        """Exact-match multi-edit, all or nothing: every `old` must match (exactly once unless replace_all)."""
        root = ws_root(ws)
        f = jail(root, body.path, must_exist=True)
        rel = policy.rel_to(root, f)
        if policy.classify_file_write(rel):
            raise ExecError(403, "forbidden", "editing .git internals is not allowed through edit; use git")
        text = f.read_text(encoding="utf-8")
        applied = []
        for i, e in enumerate(body.edits):
            n = text.count(e.old)
            if n == 0:
                raise ExecError(422, "edit_no_match", f"edit {i + 1}: text to replace was not found in {rel}",
                                edit_index=i)
            if n > 1 and not e.replace_all:
                raise ExecError(422, "edit_ambiguous", f"edit {i + 1}: text occurs {n} times in {rel}; add context "
                                                       "or set replace_all", edit_index=i)
            text = text.replace(e.old, e.new) if e.replace_all else text.replace(e.old, e.new, 1)
            applied.append({"index": i, "replacements": n if e.replace_all else 1})
        f.write_text(text, encoding="utf-8", newline="")
        return {"path": rel, "applied": applied}

    @app.post("/v1/ws/{ws}/search")
    def search(ws: str, body: SearchReq, path: str = "."):
        root = ws_root(ws)
        base = jail(root, path, must_exist=True)
        flags = 0 if body.case_sensitive else re.IGNORECASE
        try:
            rx = re.compile(body.pattern if body.regex else re.escape(body.pattern), flags)
        except re.error as e:
            raise ExecError(400, "bad_regex", str(e)) from None
        hits: list[dict] = []
        deadline = time.monotonic() + 15
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for fn in filenames:
                if time.monotonic() > deadline or len(hits) >= body.max_results:
                    return {"matches": hits, "truncated": True}
                p = Path(dirpath) / fn
                rel = policy.rel_to(root, p)
                if body.glob and not fnmatch.fnmatch(rel, body.glob) and not fnmatch.fnmatch(fn, body.glob):
                    continue
                try:
                    if p.stat().st_size > 1_000_000:
                        continue
                    data = p.read_bytes()
                except OSError:
                    continue
                if b"\x00" in data[:4000]:
                    continue
                for ln, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
                    if rx.search(line):
                        hits.append({"path": rel, "line": ln, "text": redact(line[:300])})
                        if len(hits) >= body.max_results:
                            break
        return {"matches": hits, "truncated": False}

    @app.post("/v1/ws/{ws}/move")
    def move(ws: str, body: MoveReq):
        root = ws_root(ws)
        src = jail(root, body.src, must_exist=True)
        dst = jail(root, body.dst)
        rs, rd = policy.rel_to(root, src), policy.rel_to(root, dst)
        reasons = (["overwrites an existing file"] if dst.exists() else []) + policy.classify_file_write(rd) \
            + policy.classify_file_write(rs)
        need_approval(ws, "move", f"move {rs} -> {rd}", reasons, body.approval_id, src=rs, dst=rd)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return {"src": rs, "dst": rd}

    @app.delete("/v1/ws/{ws}/file")
    def delete(ws: str, path: str, approval_id: str | None = None):
        root = ws_root(ws)
        f = jail(root, path, must_exist=True)
        rel = policy.rel_to(root, f)
        if f == root.resolve():
            raise ExecError(403, "forbidden", "cannot delete the workspace root")
        need_approval(ws, "delete", f"delete {rel}{' (directory, recursive)' if f.is_dir() else ''}",
                      ["deletes files"], approval_id, path=rel)
        if f.is_dir():
            shutil.rmtree(f)
        else:
            f.unlink()
        return {"deleted": rel}

    # ---- terminal ---------------------------------------------------------------------------------------------
    @app.post("/v1/ws/{ws}/exec")
    async def run(ws: str, body: ExecReq):
        root = ws_root(ws)
        if (body.argv is None) == (body.shell is None):
            raise ExecError(400, "validation_error", "give exactly one of argv or shell")
        cwd = jail(root, body.cwd, must_exist=True)
        line = policy.command_line(body.argv, body.shell)
        reasons = policy.classify_command(line, root, cwd)
        need_approval(ws, "exec", line, reasons, body.approval_id, line=line, cwd=policy.rel_to(root, cwd))
        env = clean_env(body.env)
        argv = build_argv(body.argv, body.shell)
        timeout = timeout_of(body.timeout_s)
        audit.write(event="exec_start", workspace=ws, command=line, cwd=policy.rel_to(root, cwd), timeout_s=timeout,
                    exec_id=body.exec_id)
        res = await asyncio.to_thread(executor.run, argv, cwd, timeout, env, body.exec_id, body.stdin)
        res["stdout"], res["stderr"] = redact(res["stdout"]), redact(res["stderr"])
        audit.write(event="exec_end", workspace=ws, exec_id=res["exec_id"], exit_code=res["exit_code"],
                    timed_out=res["timed_out"], duration_s=res["duration_s"], error=res.get("error"))
        return {"command": line, "cwd": policy.rel_to(root, cwd), **res}

    @app.post("/v1/exec/{exec_id}/cancel")
    def cancel(exec_id: str):
        ok = executor.cancel(exec_id)
        audit.write(event="exec_cancel", exec_id=exec_id, found=ok)
        return {"cancelled": ok}

    @app.get("/v1/exec/running")
    def running():
        return {"running": executor.running()}

    # ---- background processes (dev servers) -----------------------------------------------------------
    @app.post("/v1/ws/{ws}/processes", status_code=201)
    def start_process(ws: str, body: ProcessReq):
        root = ws_root(ws)
        if (body.argv is None) == (body.shell is None):
            raise ExecError(400, "validation_error", "give exactly one of argv or shell")
        cwd = jail(root, body.cwd, must_exist=True)
        line = policy.command_line(body.argv, body.shell)
        need_approval(ws, "process", line, policy.classify_command(line, root, cwd), body.approval_id, line=line,
                      cwd=policy.rel_to(root, cwd))
        try:
            b = procs.start(ws, build_argv(body.argv, body.shell), cwd, clean_env(body.env))
        except RuntimeError as e:
            raise ExecError(429, "too_many_processes", str(e)) from None
        audit.write(event="process_start", workspace=ws, process_id=b.id, command=line)
        return b.public()

    @app.get("/v1/ws/{ws}/processes")
    def list_processes(ws: str):
        ws_root(ws)
        return {"processes": [b.public() for b in procs.list(ws)]}

    @app.get("/v1/ws/{ws}/processes/{pid}")
    def process_logs(ws: str, pid: str, tail: int = 8000):
        b = procs.get(pid)
        if not b or b.workspace != ws:
            raise ExecError(404, "not_found", "no such process")
        d = b.public()
        d["log_tail"] = redact(read_tail(b.log, max(100, min(tail, 200_000))))
        return d

    @app.delete("/v1/ws/{ws}/processes/{pid}")
    def stop_process(ws: str, pid: str):
        b = procs.get(pid)
        if not b or b.workspace != ws:
            raise ExecError(404, "not_found", "no such process")
        procs.stop(pid)
        audit.write(event="process_stop", workspace=ws, process_id=pid)
        return b.public()

    @app.post("/v1/http-check")
    async def http_check(body: HttpCheck):
        """GET a URL on this machine's loopback (verifies dev servers the agent started). Loopback only."""
        url = f"http://127.0.0.1:{body.port}{body.path}"
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=body.timeout_s, follow_redirects=False) as c:
                r = await c.get(url)
            return {"url": url, "ok": True, "status": r.status_code, "content_type": r.headers.get("content-type"),
                    "body_head": redact(r.text[:2000]), "ms": round((time.monotonic() - t0) * 1000)}
        except httpx.HTTPError as e:
            return {"url": url, "ok": False, "error": f"{type(e).__name__}: {e}"[:300]}

    # ---- approvals / audit ---------------------------------------------------------------------------------
    @app.get("/v1/approvals")
    def list_approvals(status: str | None = None):
        return {"approvals": approvals.list(status)}

    @app.get("/v1/approvals/{aid}")
    def get_approval(aid: str):
        a = approvals.get(aid)
        if not a:
            raise ExecError(404, "not_found", "no such approval")
        return a.public()

    @app.post("/v1/approvals/{aid}")
    def decide(aid: str, body: Decision):
        try:
            a = approvals.decide(aid, body.decision == "approve")
        except KeyError:
            raise ExecError(404, "not_found", "no such approval") from None
        except ValueError as e:
            raise ExecError(409, "conflict", str(e)) from None
        audit.write(event="approval_decided", approval_id=aid, decision=a.status, summary=a.summary)
        return a.public()

    @app.get("/v1/audit")
    def audit_tail(n: int = 100):
        return {"entries": audit.tail(max(1, min(n, 1000)))}

    return app
