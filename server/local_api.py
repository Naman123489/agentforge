"""Local-mode API (/api/v1/local/*): local model discovery, the execution machine, and agent sessions.

Mounted by server/app.py. Local mode is off unless AF_LOCAL_MODE=1, and it is forced off in a public BYOK
deployment (AF_REQUIRE_USER_KEY=1). These routes never read X-Model-Api-Key and never call a cloud model: if
the local model or the execution machine is down, requests fail with model_unavailable / exec_unreachable.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from engine.local.exec_client import ExecClient, ExecRequestError, ExecUnavailable
from engine.local.registry import LocalRegistry, RegistryError
from engine.runtime.session import ACTIVE, SessionError, SessionManager
from engine.skills import SkillLoader
from engine.storage import StorageRoots


class AddEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=300)
    name: str | None = Field(None, max_length=80)
    api_key_env: str | None = Field(None, max_length=64)
    trusted_remote: bool = False
    extra_body: dict | None = None  # e.g. {"chat_template_kwargs": {"enable_thinking": false}} for Nemotron on vLLM


class UpdateEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    extra_body: dict | None = None


class ProbeRequest(BaseModel):
    model_key: str = Field(min_length=3, max_length=400)


class CreateWorkspace(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class SessionLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_iterations: int = Field(40, ge=1, le=200)
    wall_timeout_s: float = Field(3600, ge=30, le=86_400)
    tool_timeout_s: float = Field(300, ge=5, le=1800)
    max_reply_tokens: int = Field(2048, ge=128, le=65_536)
    verify_command: str | None = Field(None, max_length=2000)


class CreateSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: str = Field(min_length=1, max_length=64)
    model_key: str = Field(min_length=3, max_length=400)
    goal: str = Field(min_length=3, max_length=20_000)
    skills: list[str] = Field(default_factory=list, max_length=11)
    limits: SessionLimits = Field(default_factory=SessionLimits)


class SessionMessage(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)


class ApprovalDecision(BaseModel):
    approval_id: str = Field(min_length=4, max_length=64)
    decision: Literal["approve", "deny"]


class LocalMode:
    """Everything local mode needs, created once per app."""

    def __init__(self, roots: StorageRoots, enabled: bool, disabled_reason: str | None, self_port: int | None,
                 exec_client: ExecClient | None = None):
        self.roots, self.enabled, self.disabled_reason = roots, enabled, disabled_reason
        self.registry = LocalRegistry(roots, self_port=self_port) if enabled else None
        self.exec = exec_client if exec_client is not None else (ExecClient.from_env() if enabled else None)
        self.skills = SkillLoader()
        self.sessions = SessionManager(roots, self.registry, self.exec, self.skills) if enabled else None
        self.discovery_task: asyncio.Task | None = None

    def start_discovery(self) -> None:
        if self.enabled and self.registry:
            self.discovery_task = asyncio.get_running_loop().create_task(self.registry.discover())

    def stop(self) -> None:
        for s in (self.sessions.sessions.values() if self.sessions else []):
            if s.status in ACTIVE and s.task:
                s.task.cancel()


def build_local_router(lm: LocalMode, ApiError) -> APIRouter:
    r = APIRouter(prefix="/local")

    def need_enabled() -> None:
        if not lm.enabled:
            raise ApiError(403, "local_mode_disabled", lm.disabled_reason or "local mode is disabled")

    def need_exec() -> ExecClient:
        need_enabled()
        if not lm.exec:
            raise ApiError(503, "exec_unreachable", "no execution service configured: set AGENTFORGE_EXEC_URL and "
                                                    "AGENTFORGE_EXEC_TOKEN_FILE (see docs/LOCAL_MODE.md)")
        return lm.exec

    async def exec_call(coro):
        try:
            return await coro
        except ExecUnavailable as e:
            raise ApiError(503, "exec_unreachable", str(e)) from None
        except ExecRequestError as e:
            raise ApiError(e.status if e.status < 500 else 502, e.error, e.message) from None

    def session_error(e: SessionError):
        return ApiError(e.status, e.error, e.message)

    # ---- status ----------------------------------------------------------------------------------------
    @r.get("/status")
    async def status():
        out = {"enabled": lm.enabled, "disabled_reason": lm.disabled_reason, "mode": "local",
               "storage": {"local_root": str(lm.roots.local)} if lm.enabled else None,
               "exec": None, "endpoints": 0, "models": 0}
        if not lm.enabled:
            return out
        out["endpoints"] = len(lm.registry.endpoints())
        out["models"] = len(lm.registry.models())
        if lm.exec:
            try:
                h = await lm.exec.health()
                out["exec"] = {"url": lm.exec.url, "reachable": True, "machine": h.get("machine"), "os": h.get("os"),
                               "tools": h.get("tools"), "free_disk_gb": h.get("free_disk_gb")}
            except ExecUnavailable as e:
                out["exec"] = {"url": lm.exec.url, "reachable": False, "error": str(e)[:300]}
        else:
            out["exec"] = {"url": None, "reachable": False, "error": "not configured"}
        return out

    # ---- endpoints / discovery -------------------------------------------------------------------------
    @r.get("/endpoints")
    def endpoints():
        need_enabled()
        return {"endpoints": lm.registry.list_endpoints()}

    @r.post("/endpoints", status_code=201)
    async def add_endpoint(body: AddEndpoint):
        need_enabled()
        try:
            ep = lm.registry.add_endpoint(body.url, body.name, body.api_key_env, body.trusted_remote,
                                          extra_body=body.extra_body)
        except RegistryError as e:
            raise ApiError(400, "validation_error", str(e)) from None
        return await lm.registry.refresh(ep["id"])

    @r.patch("/endpoints/{eid}")
    def update_endpoint(eid: str, body: UpdateEndpoint):
        need_enabled()
        try:
            return lm.registry.update_endpoint(eid, body.extra_body)
        except KeyError:
            raise ApiError(404, "not_found", f"endpoint {eid} not found") from None
        except RegistryError as e:
            raise ApiError(400, "validation_error", str(e)) from None

    @r.delete("/endpoints/{eid}")
    def remove_endpoint(eid: str):
        need_enabled()
        if not lm.registry.remove_endpoint(eid):
            raise ApiError(404, "not_found", f"endpoint {eid} not found")
        return {"removed": eid}

    @r.post("/endpoints/{eid}/refresh")
    async def refresh_endpoint(eid: str):
        need_enabled()
        try:
            return await lm.registry.refresh(eid)
        except KeyError:
            raise ApiError(404, "not_found", f"endpoint {eid} not found") from None

    @r.post("/discover")
    async def discover():
        need_enabled()
        eps = await lm.registry.discover()
        return {"endpoints": eps, "models": lm.registry.models()}

    @r.get("/models")
    def models():
        need_enabled()
        return {"models": lm.registry.models()}

    @r.post("/models/probe")
    async def probe(body: ProbeRequest):
        need_enabled()
        try:
            return await lm.registry.probe(body.model_key)
        except KeyError:
            raise ApiError(404, "not_found", "model not in the registry; run discovery first") from None

    @r.get("/skills")
    def skills():
        return {"skills": lm.skills.list()}

    # ---- execution machine: workspaces and files ----------------------------------------------------------
    @r.get("/workspaces")
    async def workspaces():
        return await exec_call(need_exec().workspaces())

    @r.post("/workspaces", status_code=201)
    async def create_workspace(body: CreateWorkspace):
        return await exec_call(need_exec().create_workspace(body.name))

    @r.get("/workspaces/{ws}/tree")
    async def tree(ws: str, path: str = ".", depth: int = 4):
        return await exec_call(need_exec().tree(ws, path, depth))

    @r.get("/workspaces/{ws}/file")
    async def file(ws: str, path: str, offset: int = 0, limit: int = 2000):
        return await exec_call(need_exec().read(ws, path, offset, limit))

    @r.get("/workspaces/{ws}/processes")
    async def processes(ws: str):
        return await exec_call(need_exec().processes(ws))

    # ---- sessions ----------------------------------------------------------------------------------------
    @r.get("/sessions")
    def list_sessions():
        need_enabled()
        return {"items": lm.sessions.list()}

    @r.post("/sessions", status_code=202)
    async def create_session(body: CreateSession):
        need_exec()
        try:
            unknown = [s for s in body.skills if s not in lm.skills.skills]
            if unknown:
                raise ApiError(400, "validation_error", f"unknown skills: {unknown}")
            s = await lm.sessions.create(body.workspace, body.model_key, body.goal, body.skills,
                                         body.limits.model_dump(exclude_none=True))
        except SessionError as e:
            raise session_error(e) from None
        return s.public()

    @r.get("/sessions/{sid}")
    def get_session(sid: str):
        need_enabled()
        try:
            return lm.sessions.get(sid).public()
        except SessionError as e:
            raise session_error(e) from None

    @r.post("/sessions/{sid}/messages", status_code=202)
    async def message(sid: str, body: SessionMessage):
        need_enabled()
        try:
            return (await lm.sessions.message(sid, body.text)).public()
        except SessionError as e:
            raise session_error(e) from None

    @r.delete("/sessions/{sid}", status_code=202)
    def cancel(sid: str):
        need_enabled()
        try:
            return lm.sessions.cancel(sid).public()
        except SessionError as e:
            raise session_error(e) from None

    @r.post("/sessions/{sid}/approvals")
    async def decide(sid: str, body: ApprovalDecision):
        need_exec()
        try:
            return await exec_call(lm.sessions.decide(sid, body.approval_id, body.decision == "approve"))
        except SessionError as e:
            raise session_error(e) from None

    @r.get("/sessions/{sid}/events")
    async def events(sid: str, request: Request,
                     last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None):
        need_enabled()
        try:
            s = lm.sessions.get(sid)
        except SessionError as e:
            raise session_error(e) from None
        loop = asyncio.get_running_loop()
        backlog, q = s.subscribe(loop, last_event_id)

        def frame(ev: dict) -> str:
            return f"id: {ev['id']}\nevent: {ev['type']}\ndata: {json.dumps(ev, default=str)}\n\n"

        async def gen():
            try:
                yield "retry: 2000\n\n"
                for ev in backlog:
                    yield frame(ev)
                if s.status not in ACTIVE:
                    while not q.empty():
                        yield frame(q.get_nowait())
                    return
                while not await request.is_disconnected():
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    yield frame(ev)
                    if ev["type"] == "session_status":
                        return
            finally:
                s.unsubscribe(loop, q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return r
