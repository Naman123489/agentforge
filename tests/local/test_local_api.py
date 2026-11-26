"""Local-mode API and cloud/local storage isolation.

The execution service is real (in-process over ASGI, real files and processes). The model behind a session is a
ScriptedAdapter (labelled; see test_runtime.py) because a live model's output is not deterministic.
"""

from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from engine.local.discovery import Cap, EndpointProbe, ModelInfo
from engine.local.exec_client import ExecClient
from engine.router import AccountLedger, ModelRouter, RouterConfig
from engine.storage import ModeMismatch, StorageError, StorageRoots
from exec_service.app import create_app as create_exec_app
from exec_service.support import ExecConfig
from server.app import create_app
from server.local_api import LocalMode
from server.state import RunRecord
from tests.fakes import FakeClient
from tests.local.test_runtime import ScriptedAdapter, call, say

TOKEN = "t0ken-for-tests"
EXEC_TOKEN = "e" * 43


def cloud_router(tmp_path):
    cfg = RouterConfig.load("config/profiles/web-light.toml", env={})
    return ModelRouter(cfg, FakeClient(), account=AccountLedger(cfg))


@pytest.fixture()
def local_app(tmp_path, monkeypatch):
    roots = StorageRoots(tmp_path / "cloud", tmp_path / "local")
    monkeypatch.setenv("AGENTFORGE_CLOUD_ROOT", str(roots.cloud))
    monkeypatch.setenv("AGENTFORGE_LOCAL_ROOT", str(roots.local))
    xcfg = ExecConfig(workspace_root=tmp_path / "exec-ws", state_dir=tmp_path / "exec-state", machine_name="spark-test")
    exec_client = ExecClient("http://exec", EXEC_TOKEN, transport=httpx.ASGITransport(app=create_exec_app(xcfg, token=EXEC_TOKEN)))
    lm = LocalMode(roots, True, None, 8000, exec_client=exec_client)
    # A registered model whose adapter is scripted (no live model in unit tests).
    lm.registry.add_endpoint("http://127.0.0.1:11434", name="test endpoint")
    eid = lm.registry.endpoints()[0]["id"]
    info = ModelInfo(id="scripted-model", endpoint_id=eid, server_kind="ollama", context_window=8192,
                     tool_calling=Cap("yes", "test"))
    lm.registry.status[eid] = EndpointProbe(url="http://127.0.0.1:11434", kind="ollama", status="up", models=[info])
    script: list = []

    class Adapter(ScriptedAdapter):
        async def health(self):
            from engine.models.types import HealthStatus
            return HealthStatus(True, "scripted")

    monkeypatch.setattr(lm.registry, "adapter_for", lambda key, timeout_s=600: Adapter(script))
    monkeypatch.setattr(lm, "start_discovery", lambda: None)  # no network scan in unit tests
    app = create_app(base_router=cloud_router(tmp_path), data_dir=roots.cloud_runs, token=TOKEN, serve_web=False,
                     frontend_agent=None, local_mode=lm)
    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {TOKEN}"
        yield c, lm, roots, xcfg, script, info.key


def wait_session(c, sid, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = c.get(f"/api/v1/local/sessions/{sid}").json()
        if d["status"] not in ("starting", "running", "waiting_approval"):
            return d
        time.sleep(0.1)
    raise AssertionError("session did not finish")


def test_local_mode_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("AF_LOCAL_MODE", raising=False)
    monkeypatch.setenv("AGENTFORGE_LOCAL_ROOT", str(tmp_path / "local"))
    app = create_app(base_router=cloud_router(tmp_path), data_dir=tmp_path / "runs", token=TOKEN, serve_web=False,
                     frontend_agent=None)
    with TestClient(app) as c:
        h = {"Authorization": f"Bearer {TOKEN}"}
        st = c.get("/api/v1/local/status", headers=h).json()
        assert st["enabled"] is False and "AF_LOCAL_MODE" in st["disabled_reason"]
        r = c.get("/api/v1/local/models", headers=h)
        assert r.status_code == 403 and r.json()["error"] == "local_mode_disabled"
        assert c.get("/api/v1/local/status").status_code == 401  # bearer auth covers local routes too
    assert not (tmp_path / "local").exists()  # nothing is created while local mode is off


def test_local_mode_forced_off_for_public_byok(tmp_path, monkeypatch):
    monkeypatch.setenv("AF_LOCAL_MODE", "1")
    monkeypatch.setenv("AF_REQUIRE_USER_KEY", "1")
    monkeypatch.setenv("AGENTFORGE_LOCAL_ROOT", str(tmp_path / "local"))
    app = create_app(base_router=cloud_router(tmp_path), data_dir=tmp_path / "runs", token=TOKEN, serve_web=False,
                     frontend_agent=None)
    with TestClient(app) as c:
        st = c.get("/api/v1/local/status", headers={"Authorization": f"Bearer {TOKEN}"}).json()
        assert st["enabled"] is False and "public" in st["disabled_reason"]


def test_status_reports_execution_machine(local_app):
    c, *_ = local_app
    st = c.get("/api/v1/local/status").json()
    assert st["enabled"] and st["exec"]["reachable"] and st["exec"]["machine"] == "spark-test"


def test_session_end_to_end_and_storage_isolation(local_app):
    c, lm, roots, xcfg, script, key = local_app
    assert c.post("/api/v1/local/workspaces", json={"name": "demo"}).status_code == 201
    script[:] = [say("1. write file 2. finish"), call("write_file", path="hello.py", content="print('hi')\n"),
                 call("finish", status="done", summary="wrote hello.py", verify_command="python hello.py")]
    r = c.post("/api/v1/local/sessions", json={"workspace": "demo", "model_key": key, "goal": "create hello.py"})
    assert r.status_code == 202, r.text
    sid = r.json()["id"]
    d = wait_session(c, sid)
    assert d["status"] == "completed", d
    assert d["machine"]["name"] == "spark-test" and d["model_id"] == "scripted-model"
    assert (xcfg.workspace_root / "demo" / "hello.py").read_text() == "print('hi')\n"
    # stored under the local root only
    assert (roots.local_sessions / sid / "session.json").is_file()
    assert (roots.local_sessions / sid / "trace.jsonl").is_file()
    cloud_files = [p for p in roots.cloud.rglob("*") if p.is_file()] if roots.cloud.exists() else []
    assert not any(sid in str(p) for p in cloud_files)
    # cloud run history does not show local sessions and vice versa
    assert c.get("/api/v1/runs").json()["items"] == []
    assert c.get(f"/api/v1/runs/{sid}").status_code == 404
    # events stream (replay of a finished session)
    with c.stream("GET", f"/api/v1/local/sessions/{sid}/events") as s:
        body = "".join(s.iter_text())
    types = [json.loads(line[6:])["type"] for line in body.splitlines() if line.startswith("data: ")]
    assert types[0] == "session_started" and "verification_finished" in types and types[-1] == "session_status"


def test_session_rejects_banned_and_unknown_models(local_app):
    c, lm, *_ , key = local_app
    c.post("/api/v1/local/workspaces", json={"name": "w"})
    r = c.post("/api/v1/local/sessions", json={"workspace": "w", "model_key": "nope::x", "goal": "do it"})
    assert r.status_code == 404 and r.json()["error"] == "model_not_found"
    r = c.post("/api/v1/local/sessions", json={"workspace": "missing", "model_key": key, "goal": "do it"})
    assert r.status_code == 404 and r.json()["error"] == "workspace_not_found"


def test_model_down_is_not_replaced_by_cloud(local_app, monkeypatch):
    c, lm, roots, xcfg, script, key = local_app
    c.post("/api/v1/local/workspaces", json={"name": "w"})

    class Down(ScriptedAdapter):
        async def health(self):
            from engine.models.types import HealthStatus
            return HealthStatus(False, "connection refused")

    monkeypatch.setattr(lm.registry, "adapter_for", lambda key, timeout_s=600: Down([]))
    r = c.post("/api/v1/local/sessions", json={"workspace": "w", "model_key": key, "goal": "do it"})
    assert r.status_code == 503 and r.json()["error"] == "model_unavailable"


def test_cancel_session(local_app):
    c, lm, roots, xcfg, script, key = local_app
    c.post("/api/v1/local/workspaces", json={"name": "w"})
    import sys
    py = '"' + sys.executable + '"'
    script[:] = [say("p"), call("run_command", command=f'{py} -c "import time; time.sleep(60)"')]
    sid = c.post("/api/v1/local/sessions", json={"workspace": "w", "model_key": key, "goal": "wait"}).json()["id"]
    for _ in range(100):
        if any(e["type"] == "tool_call" for e in lm.sessions.get(sid).events):
            break
        time.sleep(0.05)
    assert c.delete(f"/api/v1/local/sessions/{sid}").status_code == 202
    d = wait_session(c, sid, timeout=30)
    assert d["status"] == "cancelled" and d["last_outcome"]["status"] == "cancelled"


def test_add_endpoint_validation(local_app):
    c, *_ = local_app
    for bad in ("ftp://x:1", "http://user:pw@127.0.0.1:8000", "http://8.8.8.8:8000"):
        r = c.post("/api/v1/local/endpoints", json={"url": bad})
        assert r.status_code == 400, bad


def test_skills_listed(local_app):
    c, *_ = local_app
    names = {s["name"] for s in c.get("/api/v1/local/skills").json()["skills"]}
    assert {"software-dev", "frontend", "backend", "python", "debugging", "database", "git", "testing",
            "architecture", "docs", "research"} <= names


# ---- storage separation --------------------------------------------------------------------------------------
def test_storage_roots_must_be_disjoint(tmp_path):
    with pytest.raises(StorageError):
        StorageRoots(tmp_path / "a", tmp_path / "a").validate()
    with pytest.raises(StorageError):
        StorageRoots(tmp_path / "a", tmp_path / "a" / "b").validate()
    with pytest.raises(StorageError):
        StorageRoots.from_env({"AGENTFORGE_CLOUD_ROOT": str(tmp_path / "x" / "y"), "AGENTFORGE_LOCAL_ROOT": str(tmp_path / "x")})


def test_storage_roots_from_env_and_defaults(tmp_path):
    r = StorageRoots.from_env({"AGENTFORGE_CLOUD_ROOT": str(tmp_path / "c"), "AGENTFORGE_LOCAL_ROOT": str(tmp_path / "l")})
    assert r.cloud_runs == (tmp_path / "c" / "runs").resolve() and r.local_sessions == (tmp_path / "l" / "sessions").resolve()
    d = StorageRoots.from_env({})
    assert d.cloud.name == "data" and d.local.name == "data-local"  # cloud default = the existing location
    assert d.mode_of(d.cloud / "runs" / "x") == "cloud" and d.mode_of(d.local / "sessions") == "local"
    with pytest.raises(ModeMismatch):
        d.require(d.local / "sessions" / "s", "cloud")


def test_old_run_json_loads_as_cloud_and_local_records_are_refused(tmp_path):
    d = tmp_path / "run_old"
    (d / "project").mkdir(parents=True)
    meta = {"id": "run_old", "prompt": "p", "project_name": None, "budget": {}, "options": {}, "status": "done"}
    (d / "run.json").write_text(json.dumps(meta))
    assert RunRecord.load(d).mode == "cloud"
    (d / "run.json").write_text(json.dumps({**meta, "mode": "local"}))
    with pytest.raises(ValueError):
        RunRecord.load(d)
