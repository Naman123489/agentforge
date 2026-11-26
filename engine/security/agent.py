"""Security Intelligence agent.

Lifecycle (docs/UPGRADES_PLAN.md, Phase 1):
    assess()        threat model before the build (from the contract and the request); its requirements are given to
                    the builders (security-aware building)
    scan()          after the build: every scanner runs; findings come only from executed tools
    triage()        optional model explanation (router task security_triage). It never changes a severity or a status
    remediation()   builder instructions grouped by owner (backend/frontend), used for a repair round
    verify()        re-scan and merge: a finding that disappears while its tool still ran becomes verified_fixed
    release_gate()  unresolved Critical findings block a release unless a documented risk acceptance exists

The agent never declares a project secure; reports state what the executed tools did and did not find.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from engine.agents.contract import Contract, ContractError, load_contract

from .kb import CATEGORIES
from .models import (
    Finding,
    GateResult,
    RiskAcceptance,
    SecurityReport,
    Severity,
    ThreatModel,
    ToolRun,
)
from .scanners import deps, dynamic, patterns, python_static, secrets

WEB_MARKERS = ("fastapi", "flask", "django", "express", "react", "vite", "next", "<html", "uvicorn", "koa", "@app.get",
               "app.listen(")
Progress = Callable[[str, str], None]


def project_kind(root: Path, contract: Contract | None = None) -> str:
    """web: serves HTTP or a browser UI (contract, web framework or HTML). Everything else is non_web."""
    if contract is not None and contract.endpoints:
        return "web"
    for rel in ("backend/app.py", "app.py", "main.py", "server.py", "package.json", "frontend/package.json",
                "index.html", "requirements.txt", "pyproject.toml"):
        p = root / rel
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace")[:200_000].lower()
            except OSError:
                continue
            if any(m in text for m in WEB_MARKERS):
                return "web"
    return "non_web"


def policy_for(kind: str, network_authorized: bool = False) -> dict:
    """Web projects: full web policy, online CVE lookup allowed. Non-web: offline-first; the network is used only when
    the user authorises it for this scan."""
    web = kind == "web"
    return {"name": "web" if web else "non_web_offline_first", "network": web or network_authorized,
            "network_authorized_by_user": network_authorized and not web,
            "checks": (["headers", "https", "endpoints", "authn", "authz", "cors", "db_permissions", "secrets",
                        "dependencies", "config", "supply_chain"] if web else
                       ["secrets", "dependencies", "config", "supply_chain", "malware", "agent_tools"]),
            "dynamic_testing": web}


def load_run_contract(root: Path) -> Contract | None:
    p = root / "contract" / "openapi.yaml"
    if not p.is_file():
        return None
    try:
        return load_contract(p)
    except (ContractError, OSError, ValueError):
        return None


class TriageOut(BaseModel):
    overview: str
    top_risks: list[str]
    notes: dict[str, str] = {}  # finding id -> plain-language note


class SecurityAgent:
    def __init__(self, router: Any | None = None, on_progress: Progress | None = None):
        self.router = router
        self.progress = on_progress or (lambda phase, msg: None)

    # ---- before the build ------------------------------------------------------------------------
    def assess(self, request: str, contract: Contract | None, kind: str = "web") -> ThreatModel:
        """Deterministic threat model from the contract: entry points, assets, threats and builder requirements."""
        tm = ThreatModel(project_kind=kind)  # type: ignore[arg-type]
        text = request.lower()
        reqs = [
            "Use parameterised SQL only (placeholders + parameter tuple); never build SQL with f-strings, % or +.",
            "Validate every request body with explicit Pydantic models and constrained fields; reject unknown input "
            "with 4xx and a short message (no stack traces).",
            "Never hard-code secrets, keys or passwords; read configuration from environment variables.",
            "Frontend: render user data as text only (no dangerouslySetInnerHTML/innerHTML), no eval, no secrets in "
            "frontend code or VITE_* variables.",
            "Add security headers on every response (X-Content-Type-Options: nosniff, X-Frame-Options: DENY, "
            "Referrer-Policy: no-referrer, a Content-Security-Policy).",
        ]
        if contract is None:
            tm.requirements = reqs
            return tm
        protected = [e for e in contract.endpoints if e.auth]
        tm.entry_points = [f"{e.method.upper()} {e.path}{' (auth)' if e.auth else ''}" for e in contract.endpoints]
        if any(e.path.endswith(("/login", "/register", "/signup")) for e in contract.endpoints) or protected:
            tm.assets.append("user accounts and credentials")
            tm.threats.append({"category": "authn", "threat": "credential stuffing, weak password storage, token theft",
                               "mitigation": "salted slow hash, random opaque tokens, 401 on missing/invalid tokens"})
            reqs.append("Hash passwords with hashlib.pbkdf2_hmac (>=100k iterations) and a per-user random salt; create "
                        "tokens with secrets.token_urlsafe(32).")
        if protected:
            tm.assets.append("per-user data")
            tm.threats.append({"category": "authz", "threat": "users reading or changing other users' rows (IDOR)",
                               "mitigation": "authenticate every protected operation and scope queries to the user"})
            reqs.append("Protected operations: " + ", ".join(f"{e.method.upper()} {e.path}" for e in protected[:20])
                        + ". Each must require the bearer token and filter every query by the current user's id; "
                          "return 404 (not 403) for other users' rows.")
        fields = {f.name.lower() for e in contract.endpoints for f in [*e.request, *e.query]}
        if fields & {"url", "link", "website", "callback", "webhook", "image_url", "avatar_url"}:
            tm.threats.append({"category": "ssrf", "threat": "server fetching attacker-chosen URLs",
                               "mitigation": "store URLs, never fetch them server-side"})
            reqs.append("Store URL fields as data and validate their scheme (http/https only); never fetch them on the "
                        "server.")
        if fields & {"file", "upload", "attachment", "image", "filename"} or "upload" in text:
            tm.threats.append({"category": "file_upload", "threat": "malicious uploads / path traversal",
                               "mitigation": "server-generated names, size and type limits"})
            reqs.append("Uploads: generate the stored file name server-side, limit size and type, never use the "
                        "client's file name in a path.")
        if any(e.method.upper() == "GET" and e.response_is_list for e in contract.endpoints):
            reqs.append("List endpoints return bounded results (a sensible default limit) so one request cannot dump the "
                        "whole table.")
        if any(k in text for k in ("ai", "llm", "chatbot", "assistant", "gpt", "agent")):
            tm.threats.append({"category": "prompt_injection", "threat": "untrusted text steering an LLM feature",
                               "mitigation": "keep user text out of system prompts; never execute model output"})
            reqs.append("If the app calls a language model: keep user text out of the system prompt and never execute or "
                        "eval model output.")
        tm.threats.append({"category": "xss", "threat": "stored XSS through user-generated text",
                           "mitigation": "React text rendering; no raw HTML sinks"})
        tm.threats.append({"category": "sqli", "threat": "SQL injection through query/path/body fields",
                           "mitigation": "parameterised queries"})
        tm.requirements = reqs
        return tm

    # ---- after the build -------------------------------------------------------------------------
    def scan(self, root: Path, *, target: str | None = None, contract: Contract | None = None,
             network_authorized: bool = False, dynamic_probe: bool | None = None,
             previous: SecurityReport | None = None, threat_model: ThreatModel | None = None) -> SecurityReport:
        root = Path(root)
        contract = contract if contract is not None else load_run_contract(root)
        kind = project_kind(root, contract)
        pol = policy_for(kind, network_authorized)
        findings: list[Finding] = []
        tools: list[ToolRun] = []

        def timed(name: str, fn):
            t0 = time.monotonic()
            self.progress("scan", f"running {name}")
            try:
                res = fn()
            except Exception as e:  # noqa: BLE001 - a scanner crash is reported as not executed, never as clean
                tools.append(ToolRun(tool=name, executed=False, note=f"crashed: {type(e).__name__}: {e}"[:200]))
                return
            if isinstance(res, tuple):
                fs, runs = res
                findings.extend(fs)
                tools.extend(runs if isinstance(runs, list) else [runs])
            else:
                findings.extend(res)
                tools.append(ToolRun(tool=name, executed=True, findings=len(res),
                                     duration_ms=int((time.monotonic() - t0) * 1000)))

        protected = {(e.method.upper(), e.path) for e in contract.endpoints if e.auth} if contract else None
        timed("secret_scan", lambda: secrets.scan(root))
        timed("pattern_rules", lambda: patterns.scan(root))
        timed("python_static", lambda: python_static.scan(root, protected))
        timed("dependency_audit", lambda: deps.scan(root, pol["network"]))
        run_dynamic = pol["dynamic_testing"] if dynamic_probe is None else dynamic_probe
        if run_dynamic and contract is not None:
            timed("dynamic_probe", lambda: dynamic.probe(root, contract))
        else:
            tools.append(ToolRun(tool="dynamic_probe", executed=False,
                                 note="no API contract" if contract is None else "disabled for this scan"))
        uniq: dict[str, Finding] = {}
        for f in findings:
            uniq.setdefault(f.id, f)
        report = SecurityReport(id="sec_" + uuid.uuid4().hex[:10], target=target or str(root),
                                project_kind=kind, policy=pol, findings=list(uniq.values()), tools=tools,  # type: ignore[arg-type]
                                threat_model=threat_model or (previous.threat_model if previous else None))
        if previous is not None:
            report = merge(previous, report)
        self.progress("scan", report.summary())
        return report

    async def triage(self, report: SecurityReport, stage_id: str | None = None) -> SecurityReport:
        """Plain-language overview by the economy model. Optional; failure leaves the report unchanged."""
        if self.router is None:
            return report
        open_f = [f for f in report.findings if f.verification_status == "open"][:40]
        if not open_f:
            return report
        brief = [{"id": f.id, "name": f.name, "severity": f.severity.value, "category": f.category, "file": f.file,
                  "explanation": f.explanation[:300]} for f in open_f]
        msgs = [{"role": "system", "content": "[agent:security] You explain security scan results to a developer. "
                 "You may not change severities, mark anything fixed, or say the project is secure. Reply with JSON: "
                 '{"overview": str, "top_risks": [str], "notes": {finding_id: str}}.'},
                {"role": "user", "content": "Findings from executed tools:\n" + json.dumps(brief)[:12000]}]
        try:
            res = await self.router.call("security", msgs, schema=TriageOut, task_type="security_triage",
                                         stage_id=stage_id)
            out: TriageOut = res.parsed
            report.triage = {"overview": out.overview[:2000], "top_risks": [t[:300] for t in out.top_risks[:8]],
                             "notes": {k: v[:500] for k, v in out.notes.items() if any(k == f.id for f in open_f)},
                             "model": res.model_id}
        except Exception as e:  # noqa: BLE001
            report.triage = {"error": f"triage unavailable: {type(e).__name__}"}
        return report

    # ---- remediation -----------------------------------------------------------------------------
    @staticmethod
    def remediation(report: SecurityReport, min_severity: Severity = Severity.HIGH) -> dict[str, list[str]]:
        """Builder instructions per owner for open findings at or above min_severity."""
        out: dict[str, list[str]] = {}
        for f in report.findings:
            if f.verification_status != "open" or f.severity.rank > min_severity.rank:
                continue
            owner = "frontend" if (f.file or "").startswith("frontend/") else "backend"
            where = f"{f.file}:{f.line}" if f.file and f.line else (f.file or f.component or "project")
            out.setdefault(owner, []).append(
                f"security [{f.severity.value}] {f.name} at {where}: {f.explanation} Fix: {f.remediation}")
        return out


def merge(previous: SecurityReport, current: SecurityReport) -> SecurityReport:
    """Carry statuses forward. A previously open finding absent from a scan in which its tool executed is verified
    fixed; if its tool did not run this time it stays fixed_unverified. Accepted risks stay accepted while present."""
    executed = {t.tool for t in current.tools if t.executed}
    cur = {f.id: f for f in current.findings}
    acceptances = {a.finding_id: a for a in previous.acceptances}
    for f in current.findings:
        if f.id in acceptances:
            f.verification_status = "accepted_risk"
        prev = next((p for p in previous.findings if p.id == f.id), None)
        if prev and prev.verification_status == "false_positive":
            f.verification_status = "false_positive"
    for p in previous.findings:
        if p.id in cur or p.verification_status in ("verified_fixed", "false_positive"):
            continue
        tool_ran = p.tool in executed or (p.tool in ("bandit", "python_ast") and "python_static" in executed) \
            or (p.tool == "python_ast" and "python_ast" in executed)
        gone = p.model_copy(update={"verification_status": "verified_fixed" if tool_ran else "fixed_unverified"})
        current.findings.append(gone)
    current.acceptances = list(acceptances.values())
    current.history = [*previous.history, {"report_id": previous.id, "created_at": previous.created_at,
                                           "counts": previous.counts()}][-20:]
    if current.threat_model is None:
        current.threat_model = previous.threat_model
    return current


def accept_risk(report: SecurityReport, acceptance: RiskAcceptance) -> SecurityReport:
    f = next((x for x in report.findings if x.id == acceptance.finding_id), None)
    if f is None:
        raise KeyError(acceptance.finding_id)
    if f.verification_status in ("verified_fixed",):
        raise ValueError("the finding is already fixed")
    report.acceptances = [a for a in report.acceptances if a.finding_id != f.id] + [acceptance]
    f.verification_status = "accepted_risk"
    return report


def release_gate(report: SecurityReport | None) -> GateResult:
    """Deploy gate. No report = no evidence = blocked. Open Critical findings block unless risk-accepted."""
    if report is None:
        return GateResult(allowed=False, reason="no security scan has been run for this build")
    blocking = [f.id for f in report.findings if f.severity is Severity.CRITICAL
                and f.verification_status in ("open", "fixed_unverified")]
    accepted = [f.id for f in report.findings if f.severity is Severity.CRITICAL and f.verification_status == "accepted_risk"]
    if blocking:
        return GateResult(allowed=False, blocking=blocking, accepted=accepted,
                          reason=f"{len(blocking)} unresolved critical finding(s); fix them or record a risk acceptance")
    return GateResult(allowed=True, accepted=accepted,
                      reason="no unresolved critical findings" + (f" ({len(accepted)} accepted risk(s))" if accepted else ""))


def kb_categories() -> list[str]:
    return list(CATEGORIES)
