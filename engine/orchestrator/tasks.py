"""Task orchestrator: classify -> decompose -> run steps (parallel where independent) -> verify -> report.

Each task has a folder data/tasks/<id>/ with task.json, events.jsonl and workspace/ (inputs/ holds the user's files).
Steps share a bounded, structured context: every finished step contributes {category, status, summary, outputs}
(summary capped) to the steps that depend on it, never whole transcripts.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from engine.runtime.loop import AgentRuntime, Limits

from .classify import Classification, Step, classify
from .router_adapter import RouterAdapter
from .toolbox import SYSTEM as GENERAL_SYSTEM
from .toolbox import GeneralToolbox

TERMINAL = {"completed", "done_unverified", "failed", "blocked", "incomplete", "cancelled"}
CONTEXT_CHARS = 1500


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class TaskRecord:
    id: str
    prompt: str
    dir: Path
    classification: dict
    status: str = "queued"
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    allow_network: bool = False
    run_id: str | None = None
    steps: list[dict] = field(default_factory=list)
    summary: str = ""
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
    events: list[dict] = field(default_factory=list)
    approvals: dict[str, dict] = field(default_factory=dict)
    cancel_requested: bool = False
    _subs: list = field(default_factory=list, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _waiters: dict = field(default_factory=dict, repr=False)
    worker_loop: Any = field(default=None, repr=False)
    worker_task: Any = field(default=None, repr=False)

    @property
    def workspace(self) -> Path:
        return self.dir / "workspace"

    def emit(self, type_: str, data: dict, step_id: str | None = None) -> dict:
        with self._lock:
            ev = {"id": f"tev_{self.id}_{len(self.events) + 1:05d}", "task_id": self.id, "step_id": step_id,
                  "type": type_, "timestamp": _now(), "data": data}
            self.events.append(ev)
            self.updated_at = ev["timestamp"]
            subs = list(self._subs)
        try:
            with open(self.dir / "events.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, default=str) + "\n")
        except OSError:
            pass
        for loop, q in subs:
            loop.call_soon_threadsafe(q.put_nowait, ev)
        return ev

    def subscribe(self, loop, after: int = 0):
        q: asyncio.Queue = asyncio.Queue()
        with self._lock:
            backlog = list(self.events[after:])
            self._subs.append((loop, q))
        return backlog, q

    def unsubscribe(self, loop, q) -> None:
        with self._lock:
            self._subs = [s for s in self._subs if s[1] is not q]

    def public(self) -> dict:
        return {"id": self.id, "prompt": self.prompt, "status": self.status, "created_at": self.created_at,
                "updated_at": self.updated_at, "classification": self.classification, "allow_network": self.allow_network,
                "run_id": self.run_id, "steps": self.steps, "summary": self.summary, "usage": self.usage,
                "approvals": [a for a in self.approvals.values() if a["status"] == "pending"],
                "files": self.files()}

    def files(self) -> list[dict]:
        if not self.workspace.is_dir():
            return []
        return [{"path": p.relative_to(self.workspace).as_posix(), "size_bytes": p.stat().st_size}
                for p in sorted(self.workspace.rglob("*")) if p.is_file()][:300]

    def save(self) -> None:
        d = {k: v for k, v in self.public().items() if k not in ("approvals", "files")}
        tmp = self.dir / "task.json.tmp"
        tmp.write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, self.dir / "task.json")

    @classmethod
    def load(cls, d: Path) -> TaskRecord:
        meta = json.loads((d / "task.json").read_text(encoding="utf-8"))
        rec = cls(id=meta["id"], prompt=meta["prompt"], dir=d, classification=meta["classification"],
                  status=meta["status"], created_at=meta["created_at"], updated_at=meta["updated_at"],
                  allow_network=meta.get("allow_network", False), run_id=meta.get("run_id"), steps=meta["steps"],
                  summary=meta.get("summary", ""), usage=meta.get("usage") or {})
        if rec.status not in TERMINAL:  # the process that ran it is gone
            rec.status, rec.summary = "failed", (rec.summary or "") + " (interrupted by a server restart)"
        if (d / "events.jsonl").exists():
            rec.events = [json.loads(x) for x in (d / "events.jsonl").read_text(encoding="utf-8").splitlines() if x]
        return rec


@dataclass
class Hooks:
    """What the server lends the orchestrator (keeps this module independent of FastAPI)."""
    start_run: Callable[[str, str | None], str] | None = None  # (prompt, user api key) -> run id (app builds)
    run_status: Callable[[str], dict | None] | None = None    # run id -> {"status", "error"}
    run_workspace: Callable[[str], Path | None] | None = None
    mcp_tools: Callable[[], list] | None = None               # approved MCP tools for the general agent


class TaskManager:
    def __init__(self, root: Path, base_router, hooks: Hooks | None = None, max_concurrent: int = 2):
        self.root = Path(root) / "tasks"
        self.root.mkdir(parents=True, exist_ok=True)
        self.base_router = base_router
        self.hooks = hooks or Hooks()
        self.max_concurrent = max_concurrent
        self.tasks: dict[str, TaskRecord] = {}
        for d in sorted(self.root.iterdir()):
            if (d / "task.json").exists():
                try:
                    t = TaskRecord.load(d)
                    self.tasks[t.id] = t
                except (OSError, ValueError, KeyError):
                    continue

    def active(self) -> int:
        return sum(t.status not in TERMINAL for t in self.tasks.values())

    def create(self, prompt: str, inputs: list[dict] | None = None, allow_network: bool = False,
               run_id: str | None = None, budget_usd: float = 0.5, api_key: str | None = None) -> TaskRecord:
        if self.active() >= self.max_concurrent:
            raise RuntimeError(f"{self.max_concurrent} tasks are already running")
        tid = "task_" + uuid.uuid4().hex[:12]
        d = self.root / tid
        (d / "workspace" / "inputs").mkdir(parents=True)
        for f in inputs or []:
            name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(f.get("name", "file.txt")))[:100].lstrip(".") or "file.txt"
            (d / "workspace" / "inputs" / name).write_text(str(f.get("content", "")), encoding="utf-8", newline="")
        cls = classify(prompt, has_files=bool(inputs), run_id=run_id)
        rec = TaskRecord(id=tid, prompt=prompt, dir=d, classification=cls.model_dump(), allow_network=allow_network,
                         run_id=run_id, steps=[{**s.model_dump(), "status": "pending", "summary": "", "outputs": [],
                                                "result": None} for s in cls.steps])
        rec.budget_usd = budget_usd  # type: ignore[attr-defined]
        rec.api_key = api_key  # type: ignore[attr-defined]  # BYOK: memory only, never saved or logged
        self.tasks[tid] = rec
        rec.save()
        threading.Thread(target=self._thread, args=(rec,), name=f"task-{tid}", daemon=True).start()
        return rec

    def get(self, tid: str) -> TaskRecord | None:
        return self.tasks.get(tid)

    def cancel(self, tid: str) -> None:
        t = self.tasks[tid]
        t.cancel_requested = True
        if t.worker_loop and t.worker_task:
            t.worker_loop.call_soon_threadsafe(t.worker_task.cancel)

    def decide(self, tid: str, approval_id: str, approve: bool) -> dict:
        t = self.tasks[tid]
        a = t.approvals.get(approval_id)
        if a is None or a["status"] != "pending":
            raise KeyError(approval_id)
        a["status"] = "approved" if approve else "denied"
        t.emit("approval_decided", {"approval_id": approval_id, "decision": a["status"]})
        w = t._waiters.get(approval_id)
        if w:
            loop, ev = w
            loop.call_soon_threadsafe(ev.set)
        return a

    # ---- execution --------------------------------------------------------------------------------
    def _thread(self, rec: TaskRecord) -> None:
        loop = asyncio.new_event_loop()
        rec.worker_loop = loop
        try:
            rec.worker_task = loop.create_task(self._run(rec))
            loop.run_until_complete(rec.worker_task)
        except asyncio.CancelledError:
            pass
        finally:
            loop.close()
            rec.save()

    async def _run(self, rec: TaskRecord) -> None:
        rec.status = "running"
        rec.emit("task_started", {"classification": rec.classification})
        router = self.base_router.for_run(rec.id, on_event=lambda ev: self._on_model_event(rec, ev),
                                          budget={"max_cost_usd": getattr(rec, "budget_usd", 0.5),
                                                  "max_premium_cost_usd": getattr(rec, "budget_usd", 0.5)},
                                          api_key=getattr(rec, "api_key", None))
        done: dict[str, dict] = {}
        try:
            pending = list(rec.steps)
            while pending:
                ready = [s for s in pending if all(d in done for d in s["depends_on"])]
                if not ready:  # unsatisfiable dependency: report instead of hanging
                    for s in pending:
                        s["status"], s["summary"] = "blocked", "a step it depends on did not run"
                    break
                await asyncio.gather(*(self._step(rec, s, router, done) for s in ready))
                for s in ready:
                    done[s["id"]] = s
                    pending.remove(s)
        except asyncio.CancelledError:
            for s in rec.steps:
                if s["status"] in ("pending", "running"):
                    s["status"] = "cancelled"
            rec.status, rec.summary = "cancelled", "Cancelled by the user."
            rec.emit("task_finished", {"status": rec.status, "summary": rec.summary})
            rec.save()
            raise
        statuses = [s["status"] for s in rec.steps]
        rec.status = ("completed" if all(x == "completed" for x in statuses) else
                      "failed" if any(x in ("failed", "blocked") for x in statuses) else
                      "incomplete" if any(x == "incomplete" for x in statuses) else "done_unverified")
        rec.summary = "\n".join(f"{s['id']} {s['category']}: {s['status']} - {s['summary'][:400]}" for s in rec.steps)
        u = router.usage_summary()
        rec.usage = {"input_tokens": u["input_tokens"], "output_tokens": u["output_tokens"],
                     "cost_usd": u["estimated_cost_usd"]}
        rec.emit("task_finished", {"status": rec.status, "summary": rec.summary, "usage": rec.usage})
        rec.save()

    def _on_model_event(self, rec: TaskRecord, ev: dict) -> None:
        if ev["type"] in ("model_call_ok", "model_call_failed", "route_decision", "budget_exhausted", "error"):
            d = ev.get("data") or {}
            rec.emit(ev["type"], {k: d.get(k) for k in ("model_id", "slot", "latency_s", "input_tokens", "output_tokens",
                                                        "cost_usd", "error_kind", "error", "reason", "task")
                                  if d.get(k) is not None}, ev.get("stage_id"))

    def _context(self, rec: TaskRecord, step: dict, done: dict[str, dict]) -> str:
        parts = []
        for dep in step["depends_on"]:
            s = done.get(dep)
            if s:
                parts.append(json.dumps({"step": dep, "category": s["category"], "status": s["status"],
                                         "summary": s["summary"][:CONTEXT_CHARS], "outputs": s["outputs"][:20],
                                         "result": s.get("result")}, default=str)[:CONTEXT_CHARS * 2])
        return "\n".join(parts)

    async def _step(self, rec: TaskRecord, step: dict, router, done: dict[str, dict]) -> None:
        step["status"] = "running"
        rec.emit("step_started", {"category": step["category"], "agents": step["agents"]}, step["id"])
        t0 = time.monotonic()
        try:
            if step["category"] == "app_build":
                await self._app_build(rec, step)
            elif step["category"] == "security_audit":
                await self._security(rec, step, done)
            elif step["category"] == "database":
                await self._database(rec, step, done)
            else:
                await self._general(rec, step, router, done)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a step failure is reported, never hidden
            step["status"], step["summary"] = "failed", f"{type(e).__name__}: {e}"[:500]
        step["duration_s"] = round(time.monotonic() - t0, 1)
        rec.emit("step_finished", {"status": step["status"], "summary": step["summary"][:1000],
                                   "outputs": step["outputs"]}, step["id"])
        rec.save()

    async def _app_build(self, rec: TaskRecord, step: dict) -> None:
        if not (self.hooks.start_run and self.hooks.run_status):
            step["status"], step["summary"] = "failed", "app builds are not available in this server"
            return
        rid = self.hooks.start_run(step["goal"], getattr(rec, "api_key", None))
        rec.run_id = rec.run_id or rid
        step["result"] = {"run_id": rid}
        rec.emit("agent_message", {"message": f"App build started as run {rid} (Planner -> Backend || Frontend -> "
                                              "Reviewer -> Security)", "run_id": rid}, step["id"])
        while True:
            st = self.hooks.run_status(rid) or {}
            if st.get("status") in ("done", "failed", "cancelled", "stopped"):
                break
            await asyncio.sleep(2.0)
        ok = st["status"] == "done"
        step["status"] = "completed" if ok else "failed"
        step["summary"] = (f"run {rid} verified by the Reviewer" if ok else
                           f"run {rid} ended {st['status']}: {(st.get('error') or {}).get('message', '')}")[:500]

    async def _security(self, rec: TaskRecord, step: dict, done: dict[str, dict]) -> None:
        from engine import security as sec
        rid = next((d.get("result", {}).get("run_id") for d in done.values() if (d.get("result") or {}).get("run_id")),
                   None) or rec.run_id
        ws = self.hooks.run_workspace(rid) if (rid and self.hooks.run_workspace) else None
        if ws is None or not ws.is_dir():
            step["status"] = "blocked"
            step["summary"] = "No project to scan: pick a finished run (run_id) or ask for an app build first."
            return
        report = await asyncio.to_thread(sec.SecurityAgent().scan, ws, target=rid, network_authorized=rec.allow_network,
                                         previous=sec.load_report(ws.parent))
        sec.save_report(ws.parent, report)
        out = rec.workspace / "security_report.json"
        out.write_text(report.model_dump_json(indent=1), encoding="utf-8")
        gate = sec.release_gate(report)
        step["outputs"] = ["security_report.json"]
        step["result"] = {"run_id": rid, "counts": report.counts(), "gate_allowed": gate.allowed}
        step["status"], step["summary"] = "completed", f"{report.summary()} Release gate: {gate.reason}."

    async def _database(self, rec: TaskRecord, step: dict, done: dict[str, dict]) -> None:
        from engine.db import catalog, design
        rec_out = catalog.recommend(rec.prompt)
        (rec.workspace / "db_recommendation.json").write_text(json.dumps(rec_out, indent=1), encoding="utf-8")
        step["outputs"] = ["db_recommendation.json"]
        ws = self.hooks.run_workspace(rec.run_id) if (rec.run_id and self.hooks.run_workspace) else None
        contract = ws / "contract" / "openapi.yaml" if ws else None
        if contract and contract.is_file():
            import yaml
            raw = yaml.safe_load(contract.read_text(encoding="utf-8")) or {}
            dialect = "postgres" if rec_out["recommended"] in ("supabase", "neon", "postgres") else "sqlite"
            (rec.workspace / "schema.sql").write_text(design.migration_sql(raw, dialect), encoding="utf-8")
            step["outputs"].append("schema.sql")
        step["result"] = rec_out
        step["status"] = "completed"
        step["summary"] = (f"Recommended {rec_out['recommended']}: {rec_out['reason']}."
                           + (" Schema + migration with RLS written to schema.sql (review it, then apply it from "
                              "Databases)." if "schema.sql" in step["outputs"] else
                              " Pick a run with an API contract to generate the schema."))

    async def _general(self, rec: TaskRecord, step: dict, router, done: dict[str, dict]) -> None:
        extra = self.hooks.mcp_tools() if self.hooks.mcp_tools else []
        box = GeneralToolbox(rec.workspace, allow_network=rec.allow_network, extra_tools=extra)
        sid = step["id"]

        def emit(kind: str, data: dict) -> None:
            if kind == "approval_required":
                rec.approvals[data["id"]] = {**data, "status": "pending", "step_id": sid}
            rec.emit(kind, data, sid)

        async def waiter(appr: dict) -> str:
            ev = asyncio.Event()
            rec._waiters[appr["id"]] = (asyncio.get_running_loop(), ev)
            rec.approvals.setdefault(appr["id"], {**appr, "status": "pending", "step_id": sid})
            rec.save()
            try:
                await asyncio.wait_for(ev.wait(), timeout=900)
            except TimeoutError:
                rec.approvals[appr["id"]]["status"] = "expired"
            decision = rec.approvals[appr["id"]]["status"]
            if decision == "approved":
                box.approve(appr["id"])
            return decision

        ctx = self._context(rec, step, done)
        goal = step["goal"] + (f"\n\nResults of earlier steps (structured):\n{ctx}" if ctx else "")
        if any(p.is_file() for p in (rec.workspace / "inputs").iterdir()):
            goal += "\n\nThe user's files are in inputs/."
        runtime = AgentRuntime(RouterAdapter(router, stage_id=sid), box, emit,
                               Limits(max_iterations=int(os.environ.get("AF_TASK_MAX_ITERATIONS", "24")),
                                      wall_timeout_s=float(os.environ.get("AF_TASK_WALL_S", "1200")),
                                      max_reply_tokens=8192, approval_wait_s=900),
                               approval_waiter=waiter, system_prompt=GENERAL_SYSTEM)
        out = await runtime.run(goal)
        step["status"], step["summary"] = out.status, out.summary[:2000]
        step["outputs"] = (out.verification or {}).get("checked") or []
        step["result"] = {"iterations": out.iterations, "verification": out.verification, "error": out.error}


def classify_only(prompt: str, has_files: bool = False, run_id: str | None = None) -> Classification:
    return classify(prompt, has_files, run_id)


__all__ = ["Hooks", "Step", "TaskManager", "TaskRecord", "classify_only"]
