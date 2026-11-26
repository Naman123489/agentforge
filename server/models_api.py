"""Model configuration and performance monitoring.

GET  /models/routing       task type -> slot -> model, capability needs, and prompt versions per role
PUT  /models/routing       user preferences: preferred slot per task type (A/B/C only), prompt version per role
GET  /models/performance   per model and per agent: calls, failures, latency p50/p95, tokens, cost (from run events)
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter
from pydantic import BaseModel

from engine.prompts import catalog
from engine.router import overrides
from engine.router.task import TASK_DEFAULTS

from .state import RunRecord


class RoutingUpdate(BaseModel):
    slots: dict[str, str | None] = {}
    prompts: dict[str, str | None] = {}


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 3)


def performance(runs: list[RunRecord]) -> dict:
    models: dict[str, dict] = {}
    agents: dict[str, dict] = {}
    for rec in runs:
        agent_of_stage: dict[str | None, str] = {}
        for ev in rec.events:
            t, d = ev.get("type"), ev.get("data") or {}
            if t == "route_decision":
                agent_of_stage[ev.get("stage_id")] = (d.get("task") or {}).get("agent") or "unknown"
            elif t in ("model_call_ok", "model_call_failed"):
                mid = d.get("model_id") or "unknown"
                agent = agent_of_stage.get(ev.get("stage_id"), "unknown")
                for key, bucket in ((mid, models), (agent, agents)):
                    m = bucket.setdefault(key, {"calls": 0, "failures": 0, "latencies": [], "input_tokens": 0,
                                                "output_tokens": 0, "cost_usd": 0.0, "errors": {}, "runs": set()})
                    m["runs"].add(rec.id)
                    if t == "model_call_ok":
                        m["calls"] += 1
                        m["latencies"].append(float(d.get("latency_s") or 0))
                        m["input_tokens"] += int(d.get("input_tokens") or 0)
                        m["output_tokens"] += int(d.get("output_tokens") or 0)
                        m["cost_usd"] += float(d.get("cost_usd") or 0)
                    else:
                        m["failures"] += 1
                        k = d.get("error_kind") or "error"
                        m["errors"][k] = m["errors"].get(k, 0) + 1

    def finish(bucket: dict) -> list[dict]:
        out = []
        for key, m in bucket.items():
            total = m["calls"] + m["failures"]
            lat = m.pop("latencies")
            out.append({"key": key, **{k: v for k, v in m.items() if k != "runs"}, "runs": len(m["runs"]),
                        "success_rate": round(m["calls"] / total, 3) if total else None,
                        "latency_p50_s": _pct(lat, 0.5), "latency_p95_s": _pct(lat, 0.95),
                        "cost_usd": round(m["cost_usd"], 4),
                        "tokens_per_s": round(m["output_tokens"] / sum(lat), 1) if lat and sum(lat) else None})
        return sorted(out, key=lambda x: -(x["calls"] + x["failures"]))

    return {"models": finish(models), "agents": finish(agents), "runs_analyzed": len(runs)}


def build_models_router(base_router, all_runs: Callable[[], list[RunRecord]], ApiError) -> APIRouter:
    r = APIRouter()

    def routing() -> dict:
        cfg = base_router.cfg
        prefs = overrides.snapshot()
        tasks = []
        for tt, (slot, complexity, risk, need) in TASK_DEFAULTS.items():
            chosen = overrides.preferred_slot(tt.value) or slot
            tasks.append({"task_type": tt.value, "default_slot": slot.value, "slot": chosen.value,
                          "model_id": cfg.slot(chosen).model_id, "overridden": tt.value in prefs["slots"],
                          "complexity": complexity.value, "risk": risk.value, "need": need.value})
        slots = [{"slot": s.value, "model_id": sc.model_id, "enabled": sc.enabled, "context_window": sc.context_window,
                  "reasoning": sc.reasoning, "coding": sc.coding, "timeout_s": sc.timeout_s,
                  "price_input_per_1m": sc.price_input_per_1m, "price_output_per_1m": sc.price_output_per_1m}
                 for s, sc in cfg.slots.items()]
        return {"slots": slots, "tasks": tasks, "prompts": catalog(), "preferences": prefs,
                "note": "Only the three configured slots can be selected; the dynamic policy may still escalate or "
                        "fall back between them on failures, budget or health."}

    @r.get("/models/routing")
    def get_routing():
        return routing()

    @r.put("/models/routing")
    def put_routing(body: RoutingUpdate):
        try:
            overrides.update(body.slots, body.prompts)
        except (ValueError, KeyError) as e:
            raise ApiError(422, "validation_error", str(e)) from None
        return routing()

    @r.get("/models/performance")
    def get_performance():
        return performance(all_runs())

    return r
