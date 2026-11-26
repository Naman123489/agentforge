"""Security agent: real scans of a deliberately vulnerable project, verification after fixes, and the release gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from engine.security import (
    RiskAcceptance,
    SecurityAgent,
    Severity,
    accept_risk,
    release_gate,
)
from engine.security.agent import load_run_contract, policy_for, project_kind
from engine.security.scanners import deps, patterns, python_static, secrets

from . import vuln_project


@pytest.fixture()
def vuln(tmp_path: Path) -> Path:
    return vuln_project.build(tmp_path / "proj")


def rules(findings) -> set[str]:
    return {f.rule_id for f in findings}


def test_secret_scan_masks_evidence(vuln):
    fs = secrets.scan(vuln)
    assert {"SEC-AWS", "SEC-ASSIGN"} <= rules(fs)
    for f in fs:
        assert vuln_project.fake_secret() not in (f.evidence or "")
        assert vuln_project.fake_aws() not in (f.evidence or "")
    fe = next(f for f in fs if f.rule_id == "SEC-ASSIGN")
    assert fe.file == "frontend/src/App.tsx" and fe.severity is Severity.HIGH


def test_python_static_finds_sqli_shell_cors_and_missing_auth(vuln):
    c = load_run_contract(vuln)
    protected = {(e.method.upper(), e.path) for e in c.endpoints if e.auth}
    fs, runs = python_static.scan(vuln, protected)
    r = rules(fs)
    assert "PY-SQLI" in r and "PY-CMD-SHELL" in r
    assert sum(f.rule_id == "PY-AUTHZ-MISSING" for f in fs) == 2  # POST and DELETE
    assert any(t.tool == "python_ast" and t.executed for t in runs)
    assert "PY-CORS-CRED" in rules(patterns.scan(vuln))


def test_frontend_and_supply_chain_rules(vuln):
    r = rules(patterns.scan(vuln))
    assert "JS-XSS-DSIH" in r and "MAL-PIPE-SHELL" in r
    fs, runs = deps.scan(vuln, network=False)
    script = next(f for f in fs if f.rule_id == "DEP-INSTALL-SCRIPT")
    assert script.category == "malware" and script.severity is Severity.HIGH
    osv = next(t for t in runs if t.tool == "osv_cve_lookup")
    assert osv.executed is False and "network" in osv.note  # offline: reported as not executed, not as clean


def test_typosquat_detection():
    assert deps._typosquat("reqeusts", "pypi") == "requests"
    assert deps._typosquat("raect", "npm") == "react"
    assert deps._typosquat("react", "npm") is None


def test_project_kind_and_policy(vuln, tmp_path):
    assert project_kind(vuln) == "web"
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "tool.py").write_text("def add(a, b):\n    return a + b\n")
    assert project_kind(lib) == "non_web"
    assert policy_for("non_web")["network"] is False
    assert policy_for("non_web", network_authorized=True)["network"] is True
    assert policy_for("web")["dynamic_testing"] is True


def test_full_scan_dynamic_fix_verify_and_gate(vuln):
    agent = SecurityAgent()
    first = agent.scan(vuln, network_authorized=False)
    by_rule = rules(first.findings)
    dyn = next(t for t in first.tools if t.tool == "dynamic_probe")
    assert dyn.executed, dyn.note
    assert {"DYN-AUTHZ", "DYN-SQLI", "DYN-HEADERS"} <= by_rule
    assert first.counts()["critical"] >= 2  # unauthenticated POST/DELETE, AWS key, malicious install script
    gate = release_gate(first)
    assert not gate.allowed and gate.blocking
    assert "not a guarantee" in first.summary()
    assert "secure" not in first.summary().replace("security", "").lower().replace("not a guarantee", "")

    fixes = SecurityAgent.remediation(first)
    assert fixes["backend"] and fixes["frontend"]

    vuln_project.build(vuln, fixed=True)  # the builders' repair
    second = agent.scan(vuln, previous=first)
    still_open = [f for f in second.findings if f.verification_status == "open" and f.severity.rank <= 1]
    assert not still_open, [(f.rule_id, f.file, f.component) for f in still_open]
    fixed = {f.rule_id for f in second.findings if f.verification_status == "verified_fixed"}
    assert {"PY-SQLI", "DYN-AUTHZ", "SEC-AWS", "JS-XSS-DSIH"} <= fixed
    assert release_gate(second).allowed
    assert second.history and second.history[-1]["report_id"] == first.id


def test_risk_acceptance_unblocks_only_documented_criticals(vuln):
    rep = SecurityAgent().scan(vuln, dynamic_probe=False)
    crit = [f for f in rep.findings if f.severity is Severity.CRITICAL]
    assert crit
    for f in crit[:-1]:
        accept_risk(rep, RiskAcceptance(finding_id=f.id, reason="accepted for an internal demo, rotated keys"))
    assert not release_gate(rep).allowed
    accept_risk(rep, RiskAcceptance(finding_id=crit[-1].id, reason="accepted for an internal demo, rotated keys"))
    g = release_gate(rep)
    assert g.allowed and len(g.accepted) == len(crit)
    with pytest.raises(Exception):
        RiskAcceptance(finding_id=crit[0].id, reason="ok")  # a reason is required


def test_no_report_blocks_release():
    assert not release_gate(None).allowed


def test_threat_model_requirements(vuln):
    c = load_run_contract(vuln)
    tm = SecurityAgent().assess("A notes app with an AI assistant", c)
    text = " ".join(tm.requirements)
    assert "POST /api/notes" in text and "parameterised" in text and "language model" in text
    assert any(t["category"] == "authz" for t in tm.threats)


def test_xml_namespace_is_not_plain_http(tmp_path):
    (tmp_path / "index.html").write_text("<link rel=\"icon\" href=\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'%3E\" />"
                                         "<script>fetch('http://api.example.com/x')</script>")
    hits = [f for f in patterns.scan(tmp_path) if f.rule_id == "JS-HTTP"]
    assert len(hits) == 1 and "api.example.com" in hits[0].evidence
