"""General task endpoints (/api/v1/tasks*): classify, create, observe (SSE), approve tool calls, read result files."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from engine.orchestrator.tasks import TERMINAL, TaskManager, classify_only


class TaskInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    content: str = Field(max_length=2_000_000)


class CreateTask(BaseModel):
    prompt: str = Field(min_length=3, max_length=20_000)
    inputs: list[TaskInput] = Field(default_factory=list, max_length=10)
    allow_network: bool = False  # web_fetch without asking each time (public addresses only)
    run_id: str | None = None    # an existing project for security / database steps
    budget_usd: float = Field(0.5, ge=0.01, le=20)


class ClassifyBody(BaseModel):
    prompt: str = Field(min_length=3, max_length=20_000)
    has_files: bool = False
    run_id: str | None = None


class Decision(BaseModel):
    approve: bool


def build_tasks_router(mgr: TaskManager, user_key, ApiError) -> APIRouter:
    r = APIRouter(prefix="/tasks")

    def get(tid: str):
        t = mgr.get(tid)
        if t is None:
            raise ApiError(404, "not_found", f"Task {tid} not found.")
        return t

    @r.post("/classify")
    def classify(body: ClassifyBody):
        return classify_only(body.prompt, body.has_files, body.run_id).model_dump()

    @r.post("", status_code=202)
    def create(body: CreateTask, model_api_key: Annotated[str | None, Header(alias="X-Model-Api-Key")] = None):
        key = user_key(model_api_key)
        try:
            t = mgr.create(body.prompt, [i.model_dump() for i in body.inputs], body.allow_network, body.run_id,
                           body.budget_usd, api_key=key)
        except RuntimeError as e:
            raise ApiError(429, "rate_limited", str(e), {"Retry-After": "30"}) from None
        return t.public()

    @r.get("")
    def list_tasks(limit: Annotated[int, Query(ge=1, le=100)] = 30):
        items = sorted(mgr.tasks.values(), key=lambda t: t.created_at, reverse=True)[:limit]
        return {"items": [{k: v for k, v in t.public().items() if k != "files"} for t in items]}

    @r.get("/{tid}")
    def detail(tid: str):
        return get(tid).public()

    @r.delete("/{tid}", status_code=202)
    def cancel(tid: str):
        t = get(tid)
        if t.status in TERMINAL:
            raise ApiError(409, "conflict", f"Task already finished ({t.status}).")
        mgr.cancel(tid)
        return {"accepted": True}

    @r.post("/{tid}/approvals/{aid}")
    def decide(tid: str, aid: str, body: Decision):
        get(tid)
        try:
            return mgr.decide(tid, aid, body.approve)
        except KeyError:
            raise ApiError(404, "not_found", "No pending approval with that id.") from None

    @r.get("/{tid}/timeline")
    def timeline(tid: str, after: Annotated[int, Query(ge=0)] = 0):
        """Execution events as JSON (agent monitor polling); /events streams the same events as SSE."""
        t = get(tid)
        return {"items": t.events[after:after + 500], "next": min(len(t.events), after + 500), "status": t.status}

    @r.get("/{tid}/files/content")
    def file_content(tid: str, path: Annotated[str, Query(min_length=1, max_length=400)]):
        t = get(tid)
        root = t.workspace.resolve()
        p = (root / path).resolve()
        if ".." in path.replace("\\", "/").split("/") or not p.is_relative_to(root) or not p.is_file():
            raise ApiError(404, "not_found", f"No file {path}.")
        raw = p.read_bytes()[:1_000_000]
        return {"path": path, "content": raw.decode("utf-8", errors="replace"), "truncated": p.stat().st_size > 1_000_000}

    @r.get("/{tid}/events")
    async def events(tid: str, request: Request, after: int = 0):
        t = get(tid)
        loop = asyncio.get_running_loop()
        backlog, q = t.subscribe(loop, after)

        def frame(ev: dict) -> str:
            return f"id: {ev['id']}\nevent: {ev['type']}\ndata: {json.dumps(ev, default=str)}\n\n"

        async def gen():
            try:
                for ev in backlog:
                    yield frame(ev)
                if t.status in TERMINAL:
                    return
                while not await request.is_disconnected():
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    yield frame(ev)
                    if ev["type"] == "task_finished":
                        return
            finally:
                t.unsubscribe(loop, q)

        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache",
                                                                                 "X-Accel-Buffering": "no"})

    return r
