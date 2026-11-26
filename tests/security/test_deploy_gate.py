"""The deploy path refuses a run whose security report has unresolved critical findings (release gate), and allows it
again after a documented risk acceptance. The gate runs inside deploy_preconditions, so API and pipeline share it."""

from __future__ import annotations

import pytest

from engine.agents import deploy_platform
from engine.security import (
    RiskAcceptance,
    SecurityReport,
    Severity,
    accept_risk,
    save_report,
)
from engine.security.scanners.base import finding
from server.pipeline import DeployRefused, deploy_preconditions
from server.state import RunRecord


@pytest.fixture()
def rec(tmp_path, monkeypatch):
    monkeypatch.setattr(deploy_platform, "capability", lambda: {"github_ready": True, "missing": [], "nebius_missing": []})
    r = RunRecord(id="run_gate", prompt="x", project_name="x", workspace=tmp_path / "run_gate" / "project",
                  budget={}, options={})
    r.workspace.mkdir(parents=True)
    r.checkpoints.append({"id": "cp_0", "git_tag": "stage-x-green", "stage_id": "s"})
    return r


def test_no_report_blocks(rec):
    with pytest.raises(DeployRefused, match="security release gate: no security scan"):
        deploy_preconditions(rec, "github")


def test_critical_blocks_until_risk_accepted(rec, monkeypatch):
    f = finding("SEC-AWS", "AWS key", "secrets", Severity.CRITICAL, "key in code", "secret_scan", file="backend/a.py")
    rep = SecurityReport(id="sec_1", target=rec.id, project_kind="web", policy={}, findings=[f])
    save_report(rec.workspace.parent, rep)
    with pytest.raises(DeployRefused, match="1 unresolved critical"):
        deploy_preconditions(rec, "github")
    accept_risk(rep, RiskAcceptance(finding_id=f.id, reason="test key, revoked at the provider already"))
    save_report(rec.workspace.parent, rep)
    # past the gate: the next precondition (checkpoint verification) is what refuses now
    monkeypatch.setattr(deploy_platform, "RunCheckpointVerifier",
                        lambda r: type("V", (), {"why_not": lambda *a: "checked by the next precondition"})())
    with pytest.raises(DeployRefused, match="checked by the next precondition"):
        deploy_preconditions(rec, "github")
