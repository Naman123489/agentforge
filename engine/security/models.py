"""Security report data model: findings, severities, verification status, risk acceptances, release gate result."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"

    @property
    def rank(self) -> int:  # 0 = most severe
        return ["critical", "high", "medium", "low", "info"].index(self.value)


VerificationStatus = Literal["open", "fixed_unverified", "verified_fixed", "accepted_risk", "false_positive"]


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Finding(BaseModel):
    """One issue, backed by the tool that found it. `evidence` is always redacted before it is stored."""
    id: str = ""
    rule_id: str
    name: str
    category: str
    severity: Severity
    file: str | None = None
    line: int | None = None
    component: str | None = None
    explanation: str
    impact: str
    evidence: str | None = None
    remediation: str
    tool: str
    confidence: Literal["high", "medium", "low"] = "medium"
    verification_status: VerificationStatus = "open"
    cwe: str | None = None
    owasp: str | None = None

    def fingerprint(self) -> str:
        """Stable across re-scans (no line number: lines move when code is edited above the finding)."""
        raw = f"{self.rule_id}|{self.file or self.component or ''}|{(self.evidence or '')[:80]}"
        return hashlib.sha1(raw.encode()).hexdigest()[:12]

    def model_post_init(self, _ctx) -> None:
        if not self.id:
            self.id = "sf_" + self.fingerprint()


class ToolRun(BaseModel):
    """What was executed. A tool that did not run is reported, never silently counted as clean."""
    tool: str
    executed: bool
    findings: int = 0
    duration_ms: int = 0
    note: str = ""


class RiskAcceptance(BaseModel):
    finding_id: str
    reason: str = Field(min_length=10, max_length=2000)
    accepted_by: str = "user"
    created_at: str = Field(default_factory=now_iso)
    expires_at: str | None = None


class ThreatModel(BaseModel):
    project_kind: Literal["web", "non_web"]
    assets: list[str] = Field(default_factory=list)
    entry_points: list[str] = Field(default_factory=list)
    threats: list[dict] = Field(default_factory=list)  # {category, threat, mitigation}
    requirements: list[str] = Field(default_factory=list)  # security requirements for the builders

    def brief(self, limit: int = 12) -> str:
        return "\n".join(f"- {r}" for r in self.requirements[:limit])


class GateResult(BaseModel):
    allowed: bool
    reason: str
    blocking: list[str] = Field(default_factory=list)  # finding ids
    accepted: list[str] = Field(default_factory=list)


class SecurityReport(BaseModel):
    id: str
    target: str
    project_kind: Literal["web", "non_web"]
    policy: dict
    created_at: str = Field(default_factory=now_iso)
    findings: list[Finding] = Field(default_factory=list)
    tools: list[ToolRun] = Field(default_factory=list)
    acceptances: list[RiskAcceptance] = Field(default_factory=list)
    threat_model: ThreatModel | None = None
    triage: dict | None = None  # model-assisted explanation (never changes severity or status)
    history: list[dict] = Field(default_factory=list)  # previous scans: {created_at, counts}

    def counts(self, include_closed: bool = False) -> dict[str, int]:
        out = {s.value: 0 for s in Severity}
        for f in self.findings:
            if include_closed or f.verification_status in ("open", "fixed_unverified"):
                out[f.severity.value] += 1
        return out

    def summary(self) -> str:
        """Never claims the project is secure: only what the executed tools did or did not find."""
        c = self.counts()
        not_run = [t.tool for t in self.tools if not t.executed]
        open_total = sum(c.values())
        head = (f"{open_total} unresolved finding(s): " + ", ".join(f"{n} {k}" for k, n in c.items() if n)
                if open_total else "No unresolved findings from the executed tools.")
        tail = f" Not executed: {', '.join(not_run)}." if not_run else ""
        return head + tail + " This is not a guarantee that the project is free of vulnerabilities."

    def public(self) -> dict:
        d = self.model_dump(mode="json")
        d["counts"] = self.counts()
        d["summary"] = self.summary()
        d["findings"] = sorted(d["findings"], key=lambda f: (Severity(f["severity"]).rank, f.get("file") or ""))
        return d
