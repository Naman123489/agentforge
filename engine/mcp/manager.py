"""MCP manager: server registry, connections, tool discovery, permissions, approvals and the execution log.

All MCP I/O runs on one dedicated event-loop thread (subprocess pipes and HTTP clients belong to the loop that made
them); callers on any thread use the *_sync helpers or `await manager.run(coro)`.

Files under <data>/mcp/: servers.json (no secrets), logs.jsonl (redacted). Credentials: SecretStore refs "mcp:<id>".
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from engine.models.types import ToolSpec
from engine.runtime.tools import ToolOutcome
from engine.secrets_store import SecretStore

from . import catalog as cat
from . import security as pol
from .protocol import HttpTransport, MCPClient, MCPError, StdioTransport


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class ToolState(BaseModel):
    name: str
    description: str = ""
    input_schema: dict = Field(default_factory=dict)
    annotations: dict = Field(default_factory=dict)
    hash: str = ""
    permission: Literal["allow", "ask", "deny"] = "ask"
    sensitive: bool = True
    flag: str | None = None  # "changed" | "suspicious: ..." | None


class ServerConfig(BaseModel):
    id: str
    name: str = Field(min_length=1, max_length=80)
    catalog_key: str | None = None
    transport: Literal["stdio", "streamable_http"]
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)  # non-secret variables only
    secret_env: str | None = None                      # env var that receives the stored credential (stdio)
    url: str | None = None
    auth_type: Literal["none", "bearer", "header", "env"] = "none"
    auth_header: str | None = None
    secret_ref: str | None = None
    enabled: bool = True
    allowed_paths: list[str] = Field(default_factory=list)
    timeout_s: float = Field(60.0, ge=5, le=600)
    status: Literal["disconnected", "connected", "error"] = "disconnected"
    last_error: str | None = None
    last_checked: str | None = None
    server_info: dict = Field(default_factory=dict)
    pinned: dict = Field(default_factory=dict)  # package -> exact version resolved on first connect
    tools: list[ToolState] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now)


class MCPServiceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


NAME_RE = re.compile(r"[^a-zA-Z0-9_]+")


def agent_tool_name(server: ServerConfig, tool: str) -> str:
    base = f"mcp__{NAME_RE.sub('_', server.name.lower())[:20]}__{NAME_RE.sub('_', tool)}"
    return base[:64]


class AgentMCPTool:
    """One approved MCP tool as seen by the general agent (engine/orchestrator/toolbox.py)."""

    def __init__(self, mgr: MCPManager, server: ServerConfig, tool: ToolState):
        self.mgr, self.server_id, self.tool_name, self.permission = mgr, server.id, tool.name, tool.permission
        schema = tool.input_schema or {"type": "object", "properties": {}}
        self.spec = ToolSpec(agent_tool_name(server, tool.name),
                             f"[MCP {server.name}] {tool.description[:600]}", schema)

    async def call(self, args: dict) -> ToolOutcome:
        res = await self.mgr.run(self.mgr.call_tool(self.server_id, self.tool_name, args, actor="agent",
                                                    approved=True))
        return ToolOutcome(not res["is_error"], res["text"], {"log_id": res["log_id"]},
                           error="mcp_error" if res["is_error"] else None)


class MCPManager:
    def __init__(self, data_root: Path, secrets_store: SecretStore, allowed_roots: list[Path] | None = None):
        self.dir = Path(data_root) / "mcp"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / "servers.json"
        self.log_file = self.dir / "logs.jsonl"
        self.secrets = secrets_store
        self.allowed_roots = [str(p) for p in (allowed_roots or [])]
        self._lock = threading.Lock()
        self._clients: dict[str, MCPClient] = {}
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="mcp-loop", daemon=True)
        self._thread.start()

    # ---- loop plumbing ---------------------------------------------------------------------------
    def submit(self, coro, timeout: float = 600):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    async def run(self, coro):
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self._loop))

    def shutdown(self) -> None:
        try:
            self.submit(self._close_all(), timeout=15)
        except Exception:  # noqa: BLE001
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)

    async def _close_all(self) -> None:
        for sid in list(self._clients):
            await self._disconnect(sid)

    # ---- registry --------------------------------------------------------------------------------
    def _load(self) -> dict[str, ServerConfig]:
        try:
            raw = json.loads(self.file.read_text(encoding="utf-8")) if self.file.is_file() else []
        except (OSError, ValueError):
            raw = []
        return {s["id"]: ServerConfig.model_validate(s) for s in raw}

    def _save(self, servers: dict[str, ServerConfig]) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps([s.model_dump() for s in servers.values()], indent=1), encoding="utf-8")
        os.replace(tmp, self.file)

    def _put(self, s: ServerConfig) -> None:
        with self._lock:
            servers = self._load()
            servers[s.id] = s
            self._save(servers)

    def get(self, sid: str) -> ServerConfig:
        s = self._load().get(sid)
        if s is None:
            raise MCPServiceError(404, f"No MCP server {sid}.")
        return s

    def public(self, s: ServerConfig) -> dict:
        d = s.model_dump(exclude={"secret_ref"})
        d["credential"] = self.secrets.describe(s.secret_ref)
        d["live"] = s.id in self._clients
        return d

    def list(self) -> list[dict]:
        return [self.public(s) for s in self._load().values()]

    def catalog(self) -> list[dict]:
        installed = {s.catalog_key: s.id for s in self._load().values() if s.catalog_key}
        return [{**c, "installed_id": installed.get(c["key"])} for c in cat.CATALOG]

    def add(self, *, name: str, transport: str, command: str | None = None, args: list[str] | None = None,
            env: dict[str, str] | None = None, url: str | None = None, auth_type: str = "none",
            auth_header: str | None = None, secret_env: str | None = None, credential: str | None = None,
            catalog_key: str | None = None, allowed_paths: list[str] | None = None, timeout_s: float = 60) -> dict:
        if transport == "stdio":
            if not command or any(c in command for c in "|&;<>`$\n"):
                raise MCPServiceError(422, "stdio servers need a plain command (no shell syntax)")
            if any(re.search(r"(TOKEN|SECRET|KEY|PASSWORD)", k, re.IGNORECASE) for k in (env or {})):
                raise MCPServiceError(422, "put credentials in the credential field, not in plain env variables")
        elif transport == "streamable_http":
            if not url or not re.match(r"^https://|^http://(127\.0\.0\.1|localhost)(:\d+)?/", url):
                raise MCPServiceError(422, "remote MCP servers must use https (plain http only on localhost)")
        else:
            raise MCPServiceError(422, "transport must be stdio or streamable_http (legacy SSE is not supported)")
        sid = "mcp_" + secrets.token_hex(5)
        s = ServerConfig(id=sid, name=name, catalog_key=catalog_key, transport=transport, command=command,  # type: ignore[arg-type]
                         args=args or [], env=env or {}, url=url, auth_type=auth_type, auth_header=auth_header,  # type: ignore[arg-type]
                         secret_env=secret_env, allowed_paths=allowed_paths or [], timeout_s=timeout_s)
        if credential:
            s.secret_ref = f"mcp:{sid}"
            self.secrets.put(s.secret_ref, credential)
        self._put(s)
        self.log({"event": "server_added", "server": sid, "name": name, "transport": transport})
        return self.public(s)

    def add_from_catalog(self, key: str, config: dict, credential: str | None) -> dict:
        c = cat.get(key)
        if c is None:
            raise MCPServiceError(404, f"No catalogue entry {key}.")
        for f in c.get("config_fields", []):
            v = str(config.get(f["key"], "")).strip()
            if not re.match(f["pattern"], v):
                raise MCPServiceError(422, f"{f['label']}: invalid value")
        auth = c.get("auth") or {}
        if auth.get("type") not in (None, "none") and not auth.get("optional") and not credential:
            raise MCPServiceError(422, f"{c['name']} needs {auth.get('label', 'a credential')}")
        args = [a.format(**config) for a in c.get("args", [])]
        url = config.get("url") or c.get("url")
        at = {"bearer": "bearer", "header": "header", "env": "env"}.get(auth.get("type"), "none")
        return self.add(name=c["name"], transport=c["transport"], command=c.get("command"), args=args, url=url,
                        auth_type=at if credential else "none", auth_header=auth.get("header"),
                        secret_env=auth.get("env"), credential=credential, catalog_key=key)

    def update(self, sid: str, **fields) -> dict:
        s = self.get(sid)
        cred = fields.pop("credential", None)
        for k, v in fields.items():
            if v is not None and k in ("name", "args", "env", "url", "enabled", "allowed_paths", "timeout_s"):
                setattr(s, k, v)
        if cred:
            s.secret_ref = s.secret_ref or f"mcp:{sid}"
            self.secrets.put(s.secret_ref, cred)
        self._put(s)
        if fields.get("enabled") is False:
            self.submit(self._disconnect(sid))
        return self.public(s)

    def remove(self, sid: str) -> None:
        self.get(sid)
        self.submit(self._disconnect(sid))
        with self._lock:
            servers = self._load()
            s = servers.pop(sid)
            self._save(servers)
        self.secrets.delete(s.secret_ref)
        self.log({"event": "server_removed", "server": sid})

    def set_permission(self, sid: str, tool: str, permission: str) -> dict:
        s = self.get(sid)
        t = next((x for x in s.tools if x.name == tool), None)
        if t is None:
            raise MCPServiceError(404, f"{s.name} has no tool {tool}.")
        try:
            t.permission = pol.validate_permission(t.model_dump(), permission)  # type: ignore[assignment]
        except ValueError as e:
            raise MCPServiceError(422, str(e)) from None
        if t.flag == "changed":
            t.flag = None  # reviewed
        self._put(s)
        self.log({"event": "permission_changed", "server": sid, "tool": tool, "permission": permission})
        return self.public(s)

    # ---- connections -----------------------------------------------------------------------------
    def _resolve_pins(self, s: ServerConfig) -> list[str]:
        """npx packages with @latest (or no version) are pinned to the exact version on first connect."""
        if s.command not in ("npx", "npx.cmd"):
            return s.args
        out, done = [], False
        for a in s.args:
            if done or a.startswith("-"):
                out.append(a)
                continue
            done = True  # the first non-flag argument of npx is the package; the rest are its own arguments
            m = re.match(r"^(@[a-z0-9][\w.-]*/[\w.-]+|[a-z0-9][\w.-]*)(?:@(.+))?$", a)
            if not m or (m.group(2) and m.group(2) != "latest"):
                out.append(a)  # already an exact version (or not a package spec)
                continue
            pkg = m.group(1)
            if pkg not in s.pinned:
                npm = shutil.which("npm")
                try:
                    r = subprocess.run([npm or "npm", "view", pkg, "version"], capture_output=True, text=True,
                                       timeout=60, shell=False)
                    ver = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else None
                except (OSError, subprocess.TimeoutExpired, IndexError):
                    ver = None
                if not ver:
                    raise MCPServiceError(502, f"could not resolve a version for {pkg} (npm view failed)")
                s.pinned[pkg] = ver
            out.append(f"{pkg}@{s.pinned[pkg]}")
        return out

    def _transport(self, s: ServerConfig):
        cred = self.secrets.get(s.secret_ref)
        if s.auth_type != "none" and not cred:
            raise MCPServiceError(409, f"{s.name}: the credential is not set")
        if s.transport == "stdio":
            env = dict(s.env)
            if cred and s.secret_env:
                env[s.secret_env] = cred
            return StdioTransport(s.command or "", self._resolve_pins(s), env)
        headers = {}
        if cred and s.auth_type == "bearer":
            headers["Authorization"] = f"Bearer {cred}"
        elif cred and s.auth_type == "header" and s.auth_header:
            headers[s.auth_header] = cred
        return HttpTransport(s.url or "", headers)

    async def _connect(self, sid: str) -> MCPClient:
        if sid in self._clients:
            return self._clients[sid]
        s = self.get(sid)
        if not s.enabled:
            raise MCPServiceError(409, f"{s.name} is disabled")
        transport = await asyncio.to_thread(self._transport, s)  # may pin npx package versions into s.pinned
        if s.pinned:
            fresh = self.get(sid)
            fresh.pinned = s.pinned
            self._put(fresh)
        client = MCPClient(transport, timeout=s.timeout_s)
        try:
            init = await client.start(timeout=max(s.timeout_s, 120.0))
        except (MCPError, OSError) as e:
            await client.close()
            tail = getattr(client.t, "stderr_tail", [])
            raise MCPServiceError(502, self.secrets.redact(f"{e}" + (f" ({tail[-1]})" if tail else ""))) from None
        s = self.get(sid)
        s.server_info = {**(init.get("serverInfo") or {}), "protocolVersion": init.get("protocolVersion")}
        self._put(s)
        self._clients[sid] = client
        return client

    async def _disconnect(self, sid: str) -> None:
        c = self._clients.pop(sid, None)
        if c:
            try:
                await c.close()
            except Exception:  # noqa: BLE001
                pass

    async def connect(self, sid: str) -> dict:
        """Connect (or reconnect), discover tools, apply pinning/permission rules, report health."""
        t0 = time.monotonic()
        s = self.get(sid)
        await self._disconnect(sid)
        try:
            client = await self._connect(sid)
            tools = await client.list_tools()
        except (MCPServiceError, MCPError) as e:
            await self._disconnect(sid)
            s = self.get(sid)
            s.status, s.last_error, s.last_checked = "error", self.secrets.redact(str(e))[:500], _now()
            self._put(s)
            self.log({"event": "connect_failed", "server": sid, "error": s.last_error})
            return self.public(s)
        s = self.get(sid)
        old = {t.name: t for t in s.tools}
        new: list[ToolState] = []
        for t in tools:
            name = str(t.get("name", ""))[:128]
            if not name:
                continue
            h = pol.definition_hash(t)
            prev = old.get(name)
            sus = pol.suspicious_description(t)
            st = ToolState(name=name, description=str(t.get("description") or "")[:2000],
                           input_schema=t.get("inputSchema") or {}, annotations=t.get("annotations") or {}, hash=h,
                           sensitive=pol.is_sensitive(t))
            if sus:
                st.permission, st.flag = "deny", f"suspicious: {sus}"[:200]
            elif prev and prev.hash == h:
                st.permission, st.flag = prev.permission, prev.flag
            elif prev:  # definition changed after review: back to ask
                st.permission, st.flag = "ask" if prev.permission != "deny" else "deny", "changed"
            else:
                st.permission = pol.default_permission(t)  # type: ignore[assignment]
            new.append(st)
        s.tools, s.status, s.last_error, s.last_checked = new, "connected", None, _now()
        self._put(s)
        self.log({"event": "connected", "server": sid, "tools": len(new), "ms": int((time.monotonic() - t0) * 1000)})
        return self.public(s)

    async def health(self, sid: str) -> dict:
        t0 = time.monotonic()
        try:
            client = await self._connect(sid)
            await client.ping()
            ok, err = True, None
        except (MCPServiceError, MCPError) as e:
            await self._disconnect(sid)
            ok, err = False, self.secrets.redact(str(e))[:300]
        s = self.get(sid)
        s.status, s.last_error, s.last_checked = ("connected" if ok else "error"), err, _now()
        self._put(s)
        return {"ok": ok, "error": err, "latency_ms": int((time.monotonic() - t0) * 1000)}

    async def call_tool(self, sid: str, tool: str, args: dict, *, actor: str, approved: bool) -> dict:
        """Permission, argument and output policy are enforced here, for every caller."""
        s = self.get(sid)
        t = next((x for x in s.tools if x.name == tool), None)
        log_id = "ml_" + secrets.token_hex(6)
        base = {"id": log_id, "server": sid, "server_name": s.name, "tool": tool, "actor": actor,
                "args": pol.SECRETY.sub("[REDACTED]", self.secrets.redact(json.dumps(args, default=str)))[:500]}
        if t is None:
            raise MCPServiceError(404, f"{s.name} has no tool {tool} (connect to discover tools)")
        if not s.enabled:
            raise MCPServiceError(409, f"{s.name} is disabled")
        if t.permission == "deny":
            self.log({**base, "event": "tool_call", "status": "denied_by_policy"})
            raise MCPServiceError(403, f"{tool} is denied by its permission setting")
        if t.permission == "ask" and not approved:
            self.log({**base, "event": "tool_call", "status": "approval_required"})
            raise MCPServiceError(409, f"{tool} needs approval for each call")
        why = pol.check_arguments(args, s.allowed_paths + self.allowed_roots)
        if why:
            self.log({**base, "event": "tool_call", "status": "blocked", "reason": why})
            raise MCPServiceError(422, f"blocked: {why}")
        t0 = time.monotonic()
        try:
            client = await self._connect(sid)
            result = await client.call_tool(tool, args, timeout=s.timeout_s)
        except (MCPError, MCPServiceError) as e:
            await self._disconnect(sid)
            msg = self.secrets.redact(str(e))[:500]
            self.log({**base, "event": "tool_call", "status": "error", "error": msg,
                      "ms": int((time.monotonic() - t0) * 1000)})
            return {"log_id": log_id, "is_error": True, "text": f"MCP error: {msg}", "flags": {}}
        text, flags = pol.sanitize_output(s.name, tool, result)
        text = self.secrets.redact(text)
        self.log({**base, "event": "tool_call", "status": "error" if flags["is_error"] else "ok",
                  "ms": int((time.monotonic() - t0) * 1000), "output_chars": len(text), **flags})
        return {"log_id": log_id, "is_error": flags["is_error"], "text": text, "flags": flags}

    # ---- agents and logs ---------------------------------------------------------------------------
    def agent_tools(self) -> list[AgentMCPTool]:
        """Enabled, connected-before, non-denied tools. `ask` tools pause the agent for the user's approval."""
        out = []
        for s in self._load().values():
            if s.enabled and s.status == "connected":
                out += [AgentMCPTool(self, s, t) for t in s.tools if t.permission != "deny"]
        return out[:64]

    def log(self, entry: dict) -> None:
        entry = {"at": _now(), **entry}
        with self._lock, open(self.log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")

    def logs(self, limit: int = 200, server: str | None = None) -> list[dict]:
        if not self.log_file.is_file():
            return []
        lines = self.log_file.read_text(encoding="utf-8").splitlines()[-5000:]
        items = [json.loads(x) for x in lines if x.strip()]
        if server:
            items = [x for x in items if x.get("server") == server]
        return items[-limit:][::-1]
