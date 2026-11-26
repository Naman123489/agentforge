"""General intelligence: classification, real task tools, and full tasks through the API (scripted model replies,
real agent loop, real tools, real verification)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

os.environ["AF_SERVER_NO_DEFAULT_APP"] = "1"

from engine.orchestrator.classify import classify
from engine.orchestrator.toolbox import GeneralToolbox, _public_host
from engine.router import AccountLedger, ModelRouter, RouterConfig, Slot
from server.app import create_app
from tests.fakes import FakeClient, ok

H = {"Authorization": "Bearer tok-task-tests"}
CSV = "region,product,units,revenue\nnorth,a,10,100.5\nsouth,b,4,40\nnorth,b,6,60\neast,a,1,9.5\n"


@pytest.mark.parametrize("prompt,primary", [
    ("Build a web app where users sign up and track their workouts", "app_build"),
    ("Analyze this sales CSV and tell me the average revenue per region", "data_analysis"),
    ("Draw a bar chart of monthly signups", "visualization"),
    ("Research the best open-source vector databases and compare options", "research"),
    ("Write an email announcing our new pricing to customers", "writing"),
    ("Run a security audit of my project and list vulnerabilities", "security_audit"),
    ("Design the database schema with RLS for my Supabase project", "database"),
    ("Plan a 3 week roadmap with milestones for the launch", "planning"),
])
def test_classification(prompt, primary):
    c = classify(prompt)
    assert c.primary == primary, c
    assert c.steps and c.steps[0].category == primary


def test_composite_request_is_decomposed_with_dependencies():
    c = classify("Build an online store app for books, then run a security audit of it")
    cats = [s.category for s in c.steps]
    assert cats[0] == "app_build" and "security_audit" in cats
    sec = next(s for s in c.steps if s.category == "security_audit")
    assert sec.depends_on == ["S1"] and c.complexity == "complex"
    multi = classify("Analyze the attached csv of sales and draw a line chart of revenue", has_files=True)
    assert len([s for s in multi.steps if s.agents == ["general"]]) == 1  # one general agent, all its tools
    assert {"analyze_data", "create_chart"} <= set(multi.steps[0].tools)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_toolbox_real_tools(tmp_path):
    box = GeneralToolbox(tmp_path)
    (tmp_path / "inputs").mkdir(exist_ok=True)
    (tmp_path / "inputs" / "sales.csv").write_text(CSV)
    res = run(box.call("analyze_data", {"path": "inputs/sales.csv", "group_by": "region"}))
    assert res.ok
    assert res.data["rows"] == 4 and res.data["columns"]["revenue"]["sum"] == 210.0
    assert res.data["group_by"]["groups"]["north"] == {"count": 2, "sum_units": 16.0, "sum_revenue": 160.5}
    ch = run(box.call("create_chart", {"path": "out/rev.svg", "kind": "bar", "labels": ["north", "south"],
                                       "values": [160.5, 40], "title": "Revenue"}))
    assert ch.ok and ElementTree.fromstring((tmp_path / "out" / "rev.svg").read_text()).tag.endswith("svg")
    for bad in ("../x.txt", "C:/x.txt", "/etc/passwd"):
        assert not run(box.call("write_file", {"path": bad, "content": "x"})).ok
    assert not run(box.call("write_file", {"path": "inputs/sales.csv", "content": "x"})).ok  # inputs are read-only
    v = run(box.verify_finish({"outputs": ["out/rev.svg", "missing.md"]}))
    assert v["passed"] is False and "missing.md" in v["output"]
    assert run(box.verify_finish({})) is None


def test_ssrf_guard_blocks_private_addresses(tmp_path):
    assert _public_host("127.0.0.1") and _public_host("169.254.169.254") and _public_host("10.0.0.5")
    box = GeneralToolbox(tmp_path, allow_network=True)
    r = run(box.call("web_fetch", {"url": "http://127.0.0.1:8000/api/v1/health"}))
    assert not r.ok and "non-public" in r.content
    r = run(box.call("web_fetch", {"url": "file:///etc/passwd"}))
    assert not r.ok
    assert run(GeneralToolbox(tmp_path).call("web_fetch", {"url": "https://example.com"})).error == "approval_required"


def tool_reply(name: str, args: dict, call_id: str = "c1"):
    tc = SimpleNamespace(id=call_id, type="function", function=SimpleNamespace(name=name, arguments=json.dumps(args)))
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))],
                           usage=SimpleNamespace(prompt_tokens=500, completion_tokens=80))


def make(tmp_path, *replies):
    cfg = RouterConfig.load("config/profiles/web-light.toml", env={})
    fake = FakeClient()
    fake.script(cfg.slot(Slot.A).model_id, *replies)
    base = ModelRouter(cfg, fake, account=AccountLedger(cfg))
    app = create_app(base_router=base, data_dir=tmp_path / "data" / "runs", token="tok-task-tests", auth=True,
                     serve_web=False, frontend_agent=None)
    return TestClient(app), fake


def wait(c, tid, until=lambda t: t["status"] not in ("queued", "running"), timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        t = c.get(f"/api/v1/tasks/{tid}", headers=H).json()
        if until(t):
            return t
        time.sleep(0.2)
    raise AssertionError(f"task did not reach the expected state: {t['status']}")


def test_data_task_end_to_end_is_verified(tmp_path):
    report = "# Revenue by region\n\nnorth 160.5, south 40, east 9.5 (from analyze_data)."
    c, fake = make(tmp_path,
                   ok("1. analyze 2. chart 3. report"),
                   tool_reply("analyze_data", {"path": "inputs/sales.csv", "group_by": "region"}),
                   tool_reply("create_chart", {"path": "revenue.svg", "kind": "bar", "labels": ["north", "south", "east"],
                                               "values": [160.5, 40, 9.5], "title": "Revenue by region"}),
                   tool_reply("write_file", {"path": "report.md", "content": report}),
                   tool_reply("finish", {"status": "done", "summary": "report and chart written",
                                         "outputs": ["report.md", "revenue.svg"]}))
    r = c.post("/api/v1/tasks", headers=H, json={"prompt": "Analyze this sales CSV by region and chart the revenue",
                                                 "inputs": [{"name": "sales.csv", "content": CSV}]})
    assert r.status_code == 202, r.text
    t = wait(c, r.json()["id"])
    assert t["status"] == "completed", t
    step = t["steps"][0]
    assert step["result"]["verification"]["passed"] and set(step["outputs"]) == {"report.md", "revenue.svg"}
    f = c.get(f"/api/v1/tasks/{t['id']}/files/content", headers=H, params={"path": "report.md"}).json()
    assert f["content"] == report
    assert c.get(f"/api/v1/tasks/{t['id']}/files/content", headers=H, params={"path": "../task.json"}).status_code == 404
    # the analyze_data result the model saw was computed, not invented
    tool_results = [m for call in fake.calls for m in call["messages"] if m.get("role") == "tool"]
    assert any('"sum": 210.0' in m["content"] for m in tool_results)
    assert all("tools" in call for call in fake.calls[1:])  # native tool calling through the router
    assert t["usage"]["input_tokens"] > 0


def test_unverifiable_claim_is_not_reported_completed(tmp_path):
    c, _ = make(tmp_path, ok("plan"),
                tool_reply("finish", {"status": "done", "summary": "wrote it", "outputs": ["nothing.md"]}),
                tool_reply("finish", {"status": "done", "summary": "wrote it", "outputs": ["nothing.md"]}),
                tool_reply("finish", {"status": "failed", "summary": "could not write"}))
    r = c.post("/api/v1/tasks", headers=H, json={"prompt": "Write a short memo about our office move"})
    t = wait(c, r.json()["id"])
    assert t["status"] == "failed" and t["steps"][0]["status"] == "failed"


def test_web_fetch_needs_approval_and_denial_is_respected(tmp_path):
    c, fake = make(tmp_path, ok("plan"),
                   tool_reply("web_fetch", {"url": "https://example.com/pricing"}),
                   tool_reply("finish", {"status": "blocked", "summary": "the user did not allow the fetch"}))
    r = c.post("/api/v1/tasks", headers=H, json={"prompt": "Research the pricing on https://example.com/pricing"})
    tid = r.json()["id"]
    t = wait(c, tid, until=lambda t: bool(t["approvals"]))
    appr = t["approvals"][0]
    assert appr["tool"] == "web_fetch" and "example.com" in appr["summary"]
    d = c.post(f"/api/v1/tasks/{tid}/approvals/{appr['id']}", headers=H, json={"approve": False})
    assert d.status_code == 200
    t = wait(c, tid)
    assert t["status"] == "failed" and t["steps"][0]["status"] == "blocked"
    tool_results = [m["content"] for call in fake.calls for m in call["messages"] if m.get("role") == "tool"]
    assert any("did not approve" in x for x in tool_results)


def test_security_step_without_project_is_blocked_not_faked(tmp_path):
    c, _ = make(tmp_path)
    r = c.post("/api/v1/tasks", headers=H, json={"prompt": "Run a security audit of my project"})
    t = wait(c, r.json()["id"])
    assert t["steps"][0]["category"] == "security_audit" and t["steps"][0]["status"] == "blocked"
