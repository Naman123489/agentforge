"""MCP endpoints (/api/v1/mcp/*): catalogue, server CRUD, connect/test/discover, permissions, manual tool calls
(always an explicit user action), execution logs. Credentials are write-only."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from engine.mcp.manager import MCPManager, MCPServiceError
from engine.secrets_store import SecretError


class InstallBody(BaseModel):
    config: dict = Field(default_factory=dict)
    credential: str | None = Field(default=None, max_length=8192)


class CustomServer(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    transport: Literal["stdio", "streamable_http"]
    command: str | None = Field(default=None, max_length=200)
    args: list[str] = Field(default_factory=list, max_length=40)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = Field(default=None, max_length=500)
    auth_type: Literal["none", "bearer", "header", "env"] = "none"
    auth_header: str | None = Field(default=None, max_length=80)
    secret_env: str | None = Field(default=None, max_length=80, pattern=r"^[A-Z_][A-Z0-9_]*$")
    credential: str | None = Field(default=None, max_length=8192)
    allowed_paths: list[str] = Field(default_factory=list, max_length=10)
    timeout_s: float = Field(60, ge=5, le=600)


class ServerPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    args: list[str] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    enabled: bool | None = None
    allowed_paths: list[str] | None = None
    timeout_s: float | None = Field(default=None, ge=5, le=600)
    credential: str | None = Field(default=None, max_length=8192)


class PermissionBody(BaseModel):
    permission: Literal["allow", "ask", "deny"]


class CallBody(BaseModel):
    arguments: dict = Field(default_factory=dict)
    confirm: bool = False  # the user confirms this specific call (required for `ask` tools)


def build_mcp_router(mgr: MCPManager, ApiError) -> APIRouter:
    r = APIRouter(prefix="/mcp")

    def call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except MCPServiceError as e:
            code = {403: "forbidden", 404: "not_found", 409: "conflict", 422: "validation_error"}.get(e.status,
                                                                                                    "upstream_error")
            raise ApiError(e.status, code, str(e)) from None
        except SecretError as e:
            raise ApiError(422, "validation_error", str(e)) from None

    async def acall(coro):
        try:
            return await mgr.run(coro)
        except MCPServiceError as e:
            code = {403: "forbidden", 404: "not_found", 409: "conflict", 422: "validation_error"}.get(e.status,
                                                                                                    "upstream_error")
            raise ApiError(e.status, code, str(e)) from None

    @r.get("/catalog")
    def catalog():
        return {"items": mgr.catalog()}

    @r.post("/catalog/{key}/install", status_code=201)
    def install(key: str, body: InstallBody):
        return call(mgr.add_from_catalog, key, body.config, body.credential)

    @r.get("/servers")
    def servers():
        return {"items": mgr.list()}

    @r.post("/servers", status_code=201)
    def add(body: CustomServer):
        return call(mgr.add, **body.model_dump())

    @r.get("/servers/{sid}")
    def get(sid: str):
        return call(lambda: mgr.public(mgr.get(sid)))

    @r.patch("/servers/{sid}")
    def patch(sid: str, body: ServerPatch):
        return call(mgr.update, sid, **body.model_dump())

    @r.delete("/servers/{sid}", status_code=204)
    def delete(sid: str):
        call(mgr.remove, sid)

    @r.post("/servers/{sid}/connect")
    async def connect(sid: str):
        """Connect, discover tools (tools/list) and report. Doubles as the connection test."""
        call(mgr.get, sid)
        return await acall(mgr.connect(sid))

    @r.post("/servers/{sid}/health")
    async def health(sid: str):
        call(mgr.get, sid)
        return await acall(mgr.health(sid))

    @r.post("/servers/{sid}/disconnect")
    async def disconnect(sid: str):
        call(mgr.get, sid)
        await mgr.run(mgr._disconnect(sid))
        return mgr.public(mgr.get(sid))

    @r.put("/servers/{sid}/tools/{tool}/permission")
    def permission(sid: str, tool: str, body: PermissionBody):
        return call(mgr.set_permission, sid, tool, body.permission)

    @r.post("/servers/{sid}/tools/{tool}/call")
    async def call_tool(sid: str, tool: str, body: CallBody):
        """A call the user makes from the dashboard. `ask` tools need confirm=true for this exact call."""
        return await acall(mgr.call_tool(sid, tool, body.arguments, actor="user", approved=body.confirm))

    @r.get("/logs")
    def logs(server: str | None = None, limit: int = 200):
        return {"items": mgr.logs(min(max(limit, 1), 1000), server)}

    return r
