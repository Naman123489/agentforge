"""Minimal MCP client (JSON-RPC 2.0) with two transports, no SDK dependency.

stdio            the server is a child process; one JSON message per line on stdin/stdout (MCP stdio transport).
                 It gets a minimal environment plus only its own configured variables (credential isolation).
streamable_http  JSON-RPC POSTed to one URL; the reply is application/json or a text/event-stream carrying the
                 response; the Mcp-Session-Id header returned by initialize is sent on later requests.
Every request has a timeout. Server-initiated requests (sampling, roots, elicitation) are refused: an MCP server
cannot make AgentForge call a model or reveal the filesystem.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from typing import Any

import httpx

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "agentforge", "version": "0.1.0"}
SAFE_ENV = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATHEXT",
            "COMSPEC", "PROGRAMFILES", "SYSTEMDRIVE", "LANG")
MAX_LINE = 8_000_000


class MCPError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class StdioTransport:
    def __init__(self, command: str, args: list[str], env: dict[str, str] | None = None, cwd: str | None = None):
        self.command, self.args, self.extra_env, self.cwd = command, args, env or {}, cwd
        self.proc: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self.stderr_tail: list[str] = []

    async def start(self) -> None:
        exe = shutil.which(self.command) or self.command
        env = {k: v for k, v in os.environ.items() if k.upper() in SAFE_ENV}
        env.update(self.extra_env)
        if sys.platform == "win32" and exe.lower().endswith((".cmd", ".bat")):
            argv = ["cmd.exe", "/d", "/s", "/c", exe, *self.args]  # npx.cmd and friends need cmd on Windows
        else:
            argv = [exe, *self.args]
        try:
            self.proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE,
                                                             stdout=asyncio.subprocess.PIPE,
                                                             stderr=asyncio.subprocess.PIPE, env=env, cwd=self.cwd,
                                                             limit=MAX_LINE)
        except (OSError, ValueError) as e:
            raise MCPError(f"could not start {self.command!r}: {e}") from None
        self._reader = asyncio.create_task(self._read())
        asyncio.create_task(self._read_stderr())

    async def _read(self) -> None:
        assert self.proc and self.proc.stdout
        while True:
            try:
                line = await self.proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                continue
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue  # servers sometimes log to stdout; ignore non-JSON lines
            await self._dispatch(msg)
        for f in self._pending.values():
            if not f.done():
                f.set_exception(MCPError("the MCP server exited" + (f": {self.stderr_tail[-1]}" if self.stderr_tail else "")))

    async def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                break
            self.stderr_tail = (self.stderr_tail + [line.decode(errors="replace").rstrip()[:300]])[-20:]

    async def _dispatch(self, msg: dict) -> None:
        if "id" in msg and ("result" in msg or "error" in msg):
            f = self._pending.pop(msg["id"], None)
            if f and not f.done():
                f.set_result(msg)
        elif "id" in msg and "method" in msg:  # server -> client request: refused
            await self.send({"jsonrpc": "2.0", "id": msg["id"],
                             "error": {"code": -32601, "message": "AgentForge does not serve client-side MCP methods"}})

    async def send(self, msg: dict) -> None:
        if not self.proc or not self.proc.stdin or self.proc.returncode is not None:
            raise MCPError("the MCP server is not running")
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, msg: dict, timeout: float) -> dict:
        fut = asyncio.get_running_loop().create_future()
        self._pending[msg["id"]] = fut
        await self.send(msg)
        try:
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            self._pending.pop(msg["id"], None)
            raise MCPError(f"{msg.get('method')} timed out after {timeout:.0f}s") from None

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.stdin.close()  # type: ignore[union-attr]
                await asyncio.wait_for(self.proc.wait(), 3)
            except (TimeoutError, OSError):
                try:
                    self.proc.kill()
                except ProcessLookupError:
                    pass
        if self._reader:
            self._reader.cancel()


class HttpTransport:
    def __init__(self, url: str, headers: dict[str, str] | None = None, client: httpx.AsyncClient | None = None):
        self.url = url
        self.headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                        **(headers or {})}
        self._client = client
        self.session_id: str | None = None

    async def start(self) -> None:
        self._client = self._client or httpx.AsyncClient(timeout=60.0, follow_redirects=False)

    async def _post(self, msg: dict, timeout: float) -> httpx.Response:
        h = dict(self.headers)
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        h["MCP-Protocol-Version"] = PROTOCOL_VERSION
        try:
            r = await self._client.post(self.url, json=msg, headers=h, timeout=timeout)  # type: ignore[union-attr]
        except httpx.HTTPError as e:
            raise MCPError(f"MCP server unreachable: {type(e).__name__}") from None
        if r.status_code in (401, 403):
            raise MCPError(f"the MCP server rejected the credentials ({r.status_code})", r.status_code)
        if r.status_code >= 400:
            raise MCPError(f"MCP server HTTP {r.status_code}: {r.text[:200]}", r.status_code)
        if sid := r.headers.get("mcp-session-id"):
            self.session_id = sid
        return r

    async def send(self, msg: dict) -> None:
        await self._post(msg, 30)

    async def request(self, msg: dict, timeout: float) -> dict:
        r = await self._post(msg, timeout)
        ctype = r.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            for block in r.text.split("\n\n"):
                data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
                if not data:
                    continue
                try:
                    m = json.loads(data)
                except ValueError:
                    continue
                if m.get("id") == msg["id"]:
                    return m
            raise MCPError("no response for the request in the event stream")
        try:
            return r.json()
        except ValueError:
            raise MCPError("the MCP server returned invalid JSON") from None

    async def close(self) -> None:
        if self._client:
            if self.session_id:
                try:
                    await self._client.delete(self.url, headers={**self.headers, "Mcp-Session-Id": self.session_id},
                                              timeout=5)
                except httpx.HTTPError:
                    pass
            await self._client.aclose()


class MCPClient:
    def __init__(self, transport, timeout: float = 60.0):
        self.t = transport
        self.timeout = timeout
        self._id = 0
        self.server_info: dict = {}
        self.capabilities: dict = {}

    async def _req(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method, **({"params": params} if params is not None else {})}
        resp = await self.t.request(msg, timeout or self.timeout)
        if "error" in resp:
            e = resp["error"] or {}
            raise MCPError(f"{method}: {e.get('message', 'error')}", e.get("code"))
        return resp.get("result")

    async def start(self, timeout: float = 60.0) -> dict:
        await self.t.start()
        res = await self._req("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                             "clientInfo": CLIENT_INFO}, timeout)
        self.server_info = (res or {}).get("serverInfo") or {}
        self.capabilities = (res or {}).get("capabilities") or {}
        await self.t.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return res or {}

    async def list_tools(self) -> list[dict]:
        tools, cursor = [], None
        for _ in range(20):
            res = await self._req("tools/list", {"cursor": cursor} if cursor else {})
            tools += (res or {}).get("tools") or []
            cursor = (res or {}).get("nextCursor")
            if not cursor:
                break
        return tools

    async def call_tool(self, name: str, arguments: dict, timeout: float | None = None) -> dict:
        return await self._req("tools/call", {"name": name, "arguments": arguments}, timeout) or {}

    async def ping(self) -> None:
        await self._req("ping", {}, 15)

    async def close(self) -> None:
        await self.t.close()
