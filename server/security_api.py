"""Security endpoints: reports per run, re-scan, risk acceptance, false-positive marking, knowledge base, overview."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter
from pydantic import BaseModel, Field

from engine import security as sec
from engine.security import kb

from .state import TERMINAL, RunRecord


class ScanRequest(BaseModel):
    network_authorized: bool = False  # non-web projects: the user explicitly allows the online CVE lookup
    dynamic: bool | None = None       # None = policy default (web projects get safe loopback probes)


class DecisionRequest(BaseModel):
    reason: str = Field(min_length=10, max_length=2000)
    expires_at: str | None = None


def build_security_router(get_run: Callable[[str], RunRecord], all_runs: Callable[[], list[RunRecord]],
                          ApiError) -> APIRouter:
    r = APIRouter()

    def payload(rec: RunRecord, rep: sec.SecurityReport | None) -> dict:
        gate = sec.release_gate(rep)
        return {"run_id": rec.id, "report": rep.public() if rep else None, "gate": gate.model_dump()}

    def report_or_404(rec: RunRecord) -> sec.SecurityReport:
        rep = sec.load_report(rec.workspace.parent)
        if rep is None:
            raise ApiError(404, "not_found", "No security scan for this run yet.")
        return rep

    @r.get("/security/kb")
    def knowledge_base():
        return {"categories": kb.public()}

    @r.get("/security/overview")
    def overview():
        items = []
        for rec in sorted(all_runs(), key=lambda x: x.created_at, reverse=True):
            rep = sec.load_report(rec.workspace.parent)
            if rep is None:
                continue
            gate = sec.release_gate(rep)
            items.append({"run_id": rec.id, "project_name": rec.project_name, "created_at": rep.created_at,
                          "counts": rep.counts(), "gate_allowed": gate.allowed, "gate_reason": gate.reason,
                          "project_kind": rep.project_kind,
                          "tools_not_executed": [t.tool for t in rep.tools if not t.executed]})
        return {"items": items}

    @r.get("/runs/{run_id}/security")
    def get_report(run_id: str):
        rec = get_run(run_id)
        return payload(rec, sec.load_report(rec.workspace.parent))

    @r.post("/runs/{run_id}/security/scan")
    def scan(run_id: str, body: ScanRequest):
        """Synchronous (runs in the server's thread pool): a scan takes seconds, dynamic probes up to ~30s."""
        rec = get_run(run_id)
        if rec.status not in TERMINAL:
            raise ApiError(409, "conflict", "The run is still in progress; scan it when it has finished.")
        if not rec.workspace.is_dir():
            raise ApiError(409, "conflict", "The run has no workspace to scan.")
        run_dir = rec.workspace.parent
        prev = sec.load_report(run_dir)
        rep = sec.SecurityAgent().scan(rec.workspace, target=rec.id, network_authorized=body.network_authorized,
                                       dynamic_probe=body.dynamic, previous=prev)
        sec.save_report(run_dir, rep)
        rec.emit("agent_message", None, agent="security", message=("Re-scan: " + rep.summary())[:400])
        return payload(rec, rep)

    @r.post("/runs/{run_id}/security/findings/{finding_id}/accept")
    def accept(run_id: str, finding_id: str, body: DecisionRequest):
        rec = get_run(run_id)
        rep = report_or_404(rec)
        try:
            sec.accept_risk(rep, sec.RiskAcceptance(finding_id=finding_id, reason=body.reason,
                                                    expires_at=body.expires_at))
        except KeyError:
            raise ApiError(404, "not_found", f"No finding {finding_id}.") from None
        except ValueError as e:
            raise ApiError(409, "conflict", str(e)) from None
        sec.save_report(rec.workspace.parent, rep)
        rec.emit("agent_message", None, agent="security", message=f"Risk accepted for {finding_id}: {body.reason}"[:400])
        return payload(rec, rep)

    @r.post("/runs/{run_id}/security/findings/{finding_id}/false-positive")
    def false_positive(run_id: str, finding_id: str, body: DecisionRequest):
        rec = get_run(run_id)
        rep = report_or_404(rec)
        f = next((x for x in rep.findings if x.id == finding_id), None)
        if f is None:
            raise ApiError(404, "not_found", f"No finding {finding_id}.")
        if f.severity is sec.Severity.CRITICAL:
            raise ApiError(409, "conflict", "Critical findings cannot be dismissed as false positives; fix them or "
                                            "record a risk acceptance.")
        f.verification_status = "false_positive"
        rep.acceptances = [a for a in rep.acceptances if a.finding_id != finding_id] + [
            sec.RiskAcceptance(finding_id=finding_id, reason=f"false positive: {body.reason}")]
        sec.save_report(rec.workspace.parent, rep)
        return payload(rec, rep)

    return r
