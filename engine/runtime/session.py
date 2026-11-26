"""Local agent sessions: one runtime conversation bound to one workspace, one model and one execution machine.

Persisted only under AGENTFORGE_LOCAL_ROOT/sessions/<id>/ (session.json + trace.jsonl); cloud storage is never
touched. Events use the same id/SSE scheme as cloud runs so the dashboard can reuse its stream client.
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engine.local.exec_client import ExecClient, ExecUnavailable
from engine.local.registry import LocalRegistry, RegistryError
from engine.storage import StorageRoots

from .loop import AgentRuntime, Limits
from .tools import Toolbox

ACTIVE = {"starting", "running", "waiting_approval"}


def _now() -> str:
    from engine.local.discovery import now_iso
    return now_iso()


def _new_id() -> str:
    import uuid
    return f"ses_{uuid.uuid4().hex[:12]}"


@dataclass
class LocalSession:
    id: str
    workspace: str
    model_key: str
    model_id: str
    endpoint_url: str
    machine: dict
    dir: Path
    skills: list[str] = field(default_factory=list)
    limits: dict = field(default_factory=dict)
    status: str = "idle"
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    turns: list[dict] = field(default_factory=list)  # {goal, outcome}
    pending_approval: dict | None = None
    events: list[dict] = field(default_factory=list)
    mode: str = "local"
    # runtime only
    runtime: Any = None
    task: asyncio.Task | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _subs: set = field(default_factory=set)

    def emit(self, type_: str, data: dict) -> dict:
        with self._lock:
            ev = {"id": f"evt_{self.id}_{len(self.events) + 1:06d}", "session_id": self.id, "type": type_,
                  "timestamp": _now(), "data": data}
            self.events.append(ev)
            self.updated_at = ev["timestamp"]
            subs = list(self._subs)
        if type_ == "approval_required":
            self.pending_approval, self.status = data, "waiting_approval"
        elif type_ == "approval_decided":
            self.pending_approval, self.status = None, "running"
        try:
            with open(self.dir / "trace.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, default=str) + "\n")
        except OSError:
            pass
        for loop, q in subs:
            loop.call_soon_threadsafe(q.put_nowait, ev)
        return ev

    def subscribe(self, loop, last_event_id: str | None):
        q: asyncio.Queue = asyncio.Queue()
        with self._lock:
            idx = next((i + 1 for i, e in enumerate(self.events) if e["id"] == last_event_id), 0) if last_event_id else 0
            backlog = self.events[idx:]
            self._subs.add((loop, q))
        return backlog, q

    def unsubscribe(self, loop, q) -> None:
        with self._lock:
            self._subs.discard((loop, q))

    def public(self) -> dict:
        last = self.turns[-1]["outcome"] if self.turns and self.turns[-1].get("outcome") else None
        return {"id": self.id, "mode": self.mode, "workspace": self.workspace, "model_key": self.model_key,
                "model_id": self.model_id, "endpoint_url": self.endpoint_url, "machine": self.machine,
                "skills": self.skills, "limits": self.limits, "status": self.status, "created_at": self.created_at,
                "updated_at": self.updated_at, "turns": self.turns, "pending_approval": self.pending_approval,
                "last_outcome": last, "event_count": len(self.events)}

    def save(self) -> None:
        d = self.public()
        d.pop("event_count")
        (self.dir / "session.json").write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")

    @classmethod
    def load(cls, d: Path) -> LocalSession:
        meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
        meta.pop("last_outcome", None)
        s = cls(dir=d, **meta)
        if s.mode != "local":
            raise ValueError("not a local session")
        if s.status in ACTIVE:  # the process that ran it is gone
            s.status = "failed"
            if s.turns and not s.turns[-1].get("outcome"):
                s.turns[-1]["outcome"] = {"status": "failed", "summary": "the server restarted during this turn",
                                          "error": {"kind": "server_restarted"}}
        s.pending_approval = None
        if (d / "trace.jsonl").exists():
            s.events = [json.loads(x) for x in (d / "trace.jsonl").read_text(encoding="utf-8").splitlines() if x]
        return s


def describe_machine(health: dict) -> str:
    """One line for the system prompt, built only from what the execution service reported."""
    tools = health.get("tools") or {}
    have = [t for t, ok in tools.items() if ok]
    missing = [t for t, ok in tools.items() if not ok]
    out = f"{health.get('os', 'unknown OS')} ({health.get('arch', 'unknown arch')})"
    if have:
        out += f"; available commands: {', '.join(have)}"
    if missing:
        out += f"; NOT available: {', '.join(missing)}"
    if tools and not tools.get("python") and tools.get("python3"):
        out += "; use python3, not python"
    return out


class SessionError(Exception):
    def __init__(self, status: int, error: str, message: str):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


class SessionManager:
    def __init__(self, roots: StorageRoots, registry: LocalRegistry, exec_client: ExecClient | None,
                 skills_loader=None, max_active: int = 2):
        self.roots = roots
        self.registry = registry
        self.exec = exec_client
        self.skills = skills_loader
        self.max_active = max_active
        self.sessions: dict[str, LocalSession] = {}
        roots.local_sessions.mkdir(parents=True, exist_ok=True)
        for d in sorted(roots.local_sessions.iterdir()):
            if (d / "session.json").exists():
                try:
                    s = LocalSession.load(d)
                    self.sessions[s.id] = s
                except (OSError, ValueError, TypeError):
                    continue

    def get(self, sid: str) -> LocalSession:
        s = self.sessions.get(sid)
        if not s:
            raise SessionError(404, "not_found", f"session {sid} not found")
        return s

    def list(self) -> list[dict]:
        return [s.public() for s in sorted(self.sessions.values(), key=lambda s: s.created_at, reverse=True)]

    async def create(self, workspace: str, model_key: str, goal: str, skills: list[str] | None = None,
                     limits: dict | None = None) -> LocalSession:
        if not self.exec:
            raise SessionError(503, "exec_unreachable", "no execution service configured (AGENTFORGE_EXEC_URL / "
                                                        "AGENTFORGE_EXEC_TOKEN_FILE)")
        if sum(s.status in ACTIVE for s in self.sessions.values()) >= self.max_active:
            raise SessionError(429, "rate_limited", f"{self.max_active} local sessions are already running")
        try:
            ep, info = self.registry.model(model_key)
            adapter = self.registry.adapter_for(model_key)
        except KeyError:
            raise SessionError(404, "model_not_found", f"model {model_key} is not in the local registry; refresh "
                                                       "discovery") from None
        except RegistryError as e:
            raise SessionError(403, "model_not_allowed", str(e)) from None
        health = await adapter.health()
        if not health.ok:  # no fallback to any other model, and never to cloud
            raise SessionError(503, "model_unavailable", f"{info.id} at {ep['url']} is not available: {health.detail}")
        try:
            machine = await self.exec.health()
            names = {w["name"] for w in (await self.exec.workspaces())["workspaces"]}
        except ExecUnavailable as e:
            raise SessionError(503, "exec_unreachable", str(e)) from None
        if workspace not in names:
            raise SessionError(404, "workspace_not_found", f"workspace {workspace!r} does not exist on "
                                                           f"{machine.get('machine')}")
        sid = _new_id()
        d = self.roots.local_sessions / sid
        d.mkdir(parents=True)
        s = LocalSession(id=sid, workspace=workspace, model_key=model_key, model_id=info.id, endpoint_url=ep["url"],
                         machine={"name": machine.get("machine"), "os": machine.get("os"), "url": self.exec.url},
                         dir=d, skills=list(skills or []), limits=dict(limits or {}))
        lim = Limits(**{k: v for k, v in (limits or {}).items() if k in Limits.__dataclass_fields__})
        skills_text = self.skills.render(s.skills, goal, info.context_window) if self.skills else ""
        if self.skills:
            s.skills = self.skills.last_selected
        toolbox = Toolbox(self.exec, workspace, tool_timeout_s=lim.tool_timeout_s)
        s.runtime = AgentRuntime(adapter, toolbox, s.emit, lim, skills_text=skills_text,
                                 environment=describe_machine(machine))
        self.sessions[sid] = s
        s.emit("session_started", {"workspace": workspace, "model": info.id, "endpoint": ep["url"],
                                   "machine": s.machine, "skills": s.skills, "context_window": info.context_window,
                                   "tool_mode": adapter.describe()["tool_mode"]})
        self._start_turn(s, goal)
        return s

    async def message(self, sid: str, text: str) -> LocalSession:
        s = self.get(sid)
        if s.status in ACTIVE:
            raise SessionError(409, "conflict", "the agent is still working; wait or cancel first")
        if s.runtime is None:
            raise SessionError(409, "conflict", "this session ended with a server restart; start a new session")
        self._start_turn(s, text)
        return s

    def _start_turn(self, s: LocalSession, goal: str) -> None:
        s.turns.append({"goal": goal, "started_at": _now(), "outcome": None})
        s.status = "running"
        s.save()

        async def go():
            try:
                out = await s.runtime.run(goal)
                s.turns[-1]["outcome"] = out.to_dict()
                s.status = out.status
            except asyncio.CancelledError:
                s.turns[-1]["outcome"] = {"status": "cancelled", "summary": "cancelled by the user"}
                s.status = "cancelled"
            except Exception as e:  # noqa: BLE001 - a crash must surface as failed, never as done
                s.turns[-1]["outcome"] = {"status": "failed", "summary": f"runtime error: {type(e).__name__}: {e}"[:500],
                                          "error": {"kind": "runtime_error"}}
                s.status = "failed"
                s.emit("error", {"kind": "runtime_error", "detail": str(e)[:500]})
            finally:
                s.turns[-1]["finished_at"] = _now()
                s.pending_approval = None
                s.save()
                s.emit("session_status", {"status": s.status})

        s.task = asyncio.get_running_loop().create_task(go())

    def cancel(self, sid: str) -> LocalSession:
        s = self.get(sid)
        if s.status not in ACTIVE or not s.task:
            raise SessionError(409, "conflict", f"session is {s.status}, nothing to cancel")
        s.task.cancel()
        s.emit("cancel_requested", {})
        return s

    async def decide(self, sid: str, approval_id: str, approve: bool) -> dict:
        s = self.get(sid)
        if not s.pending_approval or s.pending_approval.get("id") != approval_id:
            raise SessionError(409, "conflict", "no such pending approval in this session")
        return await self.exec.decide(approval_id, approve)
