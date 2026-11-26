"""Client for the execution service (exec_service/), used by the local runtime and the local API.

    AGENTFORGE_EXEC_URL         default http://127.0.0.1:8765 (an SSH tunnel to the Spark, or a service on this PC)
    AGENTFORGE_EXEC_TOKEN_FILE  path to the service's token file (copied from the execution machine)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx


class ExecUnavailable(Exception):
    """The execution machine cannot be reached (down, tunnel closed, wrong URL)."""


class ExecRequestError(Exception):
    def __init__(self, status: int, error: str, message: str, body: dict):
        super().__init__(f"{error}: {message}")
        self.status, self.error, self.message, self.body = status, error, message, body


class ApprovalRequired(ExecRequestError):
    @property
    def approval(self) -> dict:
        return self.body.get("approval") or {}


class ExecClient:
    def __init__(self, url: str, token: str, timeout_s: float = 60.0, transport: httpx.AsyncBaseTransport | None = None):
        self.url = url.rstrip("/")
        self._token = token
        self.timeout_s = timeout_s
        self._transport = transport

    @classmethod
    def from_env(cls, env=None) -> ExecClient | None:
        env = os.environ if env is None else env
        url = env.get("AGENTFORGE_EXEC_URL", "http://127.0.0.1:8765")
        tf = env.get("AGENTFORGE_EXEC_TOKEN_FILE")
        if not tf:
            default = Path(env.get("AGENTFORGE_EXEC_STATE") or Path.home() / ".agentforge-exec") / "token"
            tf = str(default) if default.exists() else ""
        if not tf or not Path(tf).expanduser().is_file():
            return None
        return cls(url, Path(tf).expanduser().read_text(encoding="utf-8").strip())

    def describe(self) -> dict:
        return {"url": self.url}

    async def request(self, method: str, path: str, *, json: Any = None, params: dict | None = None,
                      timeout_s: float | None = None) -> dict:
        try:
            async with httpx.AsyncClient(timeout=timeout_s or self.timeout_s, transport=self._transport) as c:
                r = await c.request(method, f"{self.url}{path}", json=json, params=params,
                                    headers={"Authorization": f"Bearer {self._token}"})
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise ExecUnavailable(f"execution service at {self.url} is unreachable: {e}") from e
        except httpx.TimeoutException as e:
            raise ExecUnavailable(f"execution service at {self.url} timed out: {e}") from e
        except httpx.HTTPError as e:
            raise ExecUnavailable(f"execution service connection failed: {type(e).__name__}: {e}") from e
        try:
            body = r.json()
        except ValueError:
            body = {"error": "bad_response", "message": r.text[:300]}
        if r.status_code >= 400:
            cls = ApprovalRequired if r.status_code == 409 and body.get("error") == "approval_required" else ExecRequestError
            raise cls(r.status_code, body.get("error", "error"), body.get("message", ""), body)
        return body

    # convenience wrappers
    async def health(self) -> dict:
        return await self.request("GET", "/v1/health", timeout_s=5)

    async def workspaces(self) -> dict:
        return await self.request("GET", "/v1/workspaces")

    async def create_workspace(self, name: str) -> dict:
        return await self.request("POST", "/v1/workspaces", json={"name": name})

    async def tree(self, ws: str, path: str = ".", depth: int = 3) -> dict:
        return await self.request("GET", f"/v1/ws/{ws}/tree", params={"path": path, "depth": depth})

    async def read(self, ws: str, path: str, offset: int = 0, limit: int = 400) -> dict:
        return await self.request("GET", f"/v1/ws/{ws}/file", params={"path": path, "offset": offset, "limit": limit})

    async def write(self, ws: str, path: str, content: str, approval_id: str | None = None) -> dict:
        return await self.request("PUT", f"/v1/ws/{ws}/file", json={"path": path, "content": content,
                                                                    "approval_id": approval_id})

    async def edit(self, ws: str, path: str, edits: list[dict]) -> dict:
        return await self.request("POST", f"/v1/ws/{ws}/edit", json={"path": path, "edits": edits})

    async def search(self, ws: str, pattern: str, regex: bool = False, glob: str | None = None) -> dict:
        return await self.request("POST", f"/v1/ws/{ws}/search", json={"pattern": pattern, "regex": regex,
                                                                       "glob": glob, "max_results": 50})

    async def delete(self, ws: str, path: str, approval_id: str | None = None) -> dict:
        return await self.request("DELETE", f"/v1/ws/{ws}/file", params={"path": path, "approval_id": approval_id}
                                  if approval_id else {"path": path})

    async def exec(self, ws: str, *, argv: list[str] | None = None, shell: str | None = None, cwd: str = ".",
                   timeout_s: float | None = None, approval_id: str | None = None, exec_id: str | None = None) -> dict:
        body = {"argv": argv, "shell": shell, "cwd": cwd, "timeout_s": timeout_s, "approval_id": approval_id,
                "exec_id": exec_id}
        return await self.request("POST", f"/v1/ws/{ws}/exec", json=body, timeout_s=(timeout_s or 120) + 30)

    async def cancel(self, exec_id: str) -> dict:
        return await self.request("POST", f"/v1/exec/{exec_id}/cancel", timeout_s=20)

    async def start_process(self, ws: str, *, shell: str, cwd: str = ".", approval_id: str | None = None) -> dict:
        return await self.request("POST", f"/v1/ws/{ws}/processes", json={"shell": shell, "cwd": cwd,
                                                                          "approval_id": approval_id})

    async def process(self, ws: str, pid: str, tail: int = 4000) -> dict:
        return await self.request("GET", f"/v1/ws/{ws}/processes/{pid}", params={"tail": tail})

    async def processes(self, ws: str) -> dict:
        return await self.request("GET", f"/v1/ws/{ws}/processes")

    async def stop_process(self, ws: str, pid: str) -> dict:
        return await self.request("DELETE", f"/v1/ws/{ws}/processes/{pid}")

    async def http_check(self, port: int, path: str = "/") -> dict:
        return await self.request("POST", "/v1/http-check", json={"port": port, "path": path})

    async def approval(self, aid: str) -> dict:
        return await self.request("GET", f"/v1/approvals/{aid}")

    async def decide(self, aid: str, approve: bool) -> dict:
        return await self.request("POST", f"/v1/approvals/{aid}", json={"decision": "approve" if approve else "deny"})

    async def approvals(self, status: str | None = None) -> dict:
        return await self.request("GET", "/v1/approvals", params={"status": status} if status else None)
