"""Execution service: real files in a temp workspace root, real subprocesses. Nothing here is mocked."""

from __future__ import annotations

import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

from exec_service.app import create_app
from exec_service.support import ExecConfig

TOKEN = "t" * 43
PY = sys.executable


@pytest.fixture()
def svc(tmp_path):
    cfg = ExecConfig(workspace_root=tmp_path / "ws", state_dir=tmp_path / "state", machine_name="test",
                     default_timeout_s=30, approval_ttl_s=60)
    app = create_app(cfg, token=TOKEN)
    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {TOKEN}"
        assert c.post("/v1/workspaces", json={"name": "proj"}).status_code == 201
        yield c, cfg


def test_auth_required(svc):
    c, _ = svc
    assert c.get("/v1/health", headers={"Authorization": ""}).status_code == 200  # health is public (no data)
    r = c.get("/v1/workspaces", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    assert TOKEN not in r.text


def test_write_read_edit_search(svc):
    c, cfg = svc
    assert c.put("/v1/ws/proj/file", json={"path": "src/app.py", "content": "def add(a, b):\n    return a - b\n"}).json()["created"]
    assert (cfg.workspace_root / "proj" / "src" / "app.py").is_file()
    r = c.get("/v1/ws/proj/file", params={"path": "src/app.py"}).json()
    assert "a - b" in r["content"] and r["total_lines"] == 2
    r = c.post("/v1/ws/proj/edit", json={"path": "src/app.py", "edits": [
        {"old": "a - b", "new": "a + b"}, {"old": "def add", "new": "def add_numbers"}]})
    assert r.status_code == 200, r.text
    text = (cfg.workspace_root / "proj" / "src" / "app.py").read_text()
    assert "def add_numbers(a, b):\n    return a + b" in text
    # all-or-nothing: second edit fails -> first is not applied
    r = c.post("/v1/ws/proj/edit", json={"path": "src/app.py", "edits": [
        {"old": "a + b", "new": "a * b"}, {"old": "does not exist", "new": "x"}]})
    assert r.status_code == 422 and r.json()["error"] == "edit_no_match"
    assert "a + b" in (cfg.workspace_root / "proj" / "src" / "app.py").read_text()
    hits = c.post("/v1/ws/proj/search", json={"pattern": "add_numbers"}).json()["matches"]
    assert hits == [{"path": "src/app.py", "line": 1, "text": "def add_numbers(a, b):"}]
    tree = c.get("/v1/ws/proj/tree").json()["entries"]
    assert {"path": "src", "type": "dir"} in tree


@pytest.mark.parametrize("bad", ["../escape.txt", "..\\escape.txt", "/etc/passwd", "C:\\Windows\\win.ini",
                                 "src/../../escape.txt", "\\\\server\\share\\x", "nul", "a/CON.txt", "x\x00y"])
def test_path_traversal_refused(svc, bad):
    c, cfg = svc
    r = c.put("/v1/ws/proj/file", json={"path": bad, "content": "pwned"})
    assert r.status_code in (403, 422), (bad, r.status_code, r.text)
    assert not (cfg.workspace_root / "escape.txt").exists()
    assert not (cfg.workspace_root.parent / "escape.txt").exists()


def test_symlink_escape_refused(svc, tmp_path):
    c, cfg = svc
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    link = cfg.workspace_root / "proj" / "link.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks need privileges on this OS")
    r = c.get("/v1/ws/proj/file", params={"path": "link.txt"})
    assert r.status_code == 403


def test_workspace_name_validated(svc):
    c, _ = svc
    for name in ("..", ".hidden", "a/b", "x" * 80):
        assert c.post("/v1/workspaces", json={"name": name}).status_code in (400, 404, 422)
    assert c.get("/v1/ws/..%2F/tree").status_code in (400, 404)


def test_exec_real_command_and_exit_codes(svc):
    c, _ = svc
    r = c.post("/v1/ws/proj/exec", json={"argv": [PY, "-c", "import os,sys; print(os.getcwd()); sys.exit(3)"]}).json()
    assert r["exit_code"] == 3 and r["stdout"].strip().endswith("proj")
    r = c.post("/v1/ws/proj/exec", json={"shell": "echo hello"}).json()
    assert r["exit_code"] == 0 and "hello" in r["stdout"]
    r = c.post("/v1/ws/proj/exec", json={"argv": ["definitely-not-a-command-xyz"]}).json()
    assert r["error"] == "command_not_found"


def test_exec_env_is_scrubbed_and_secrets_redacted(svc, monkeypatch):
    c, _ = svc
    os.environ["NEBIUS_API_KEY"] = "nebius-secret-value-123456"
    try:
        r = c.post("/v1/ws/proj/exec", json={"argv": [PY, "-c", "import os; print(os.environ.get('NEBIUS_API_KEY'))"]}).json()
        assert r["stdout"].strip() == "None"
        r = c.post("/v1/ws/proj/exec", json={"argv": [PY, "-c", "print('ghp_' + 'a'*36)"]}).json()
        assert "[REDACTED]" in r["stdout"] and "aaaaaaaaaaaaaaaa" not in r["stdout"]
    finally:
        del os.environ["NEBIUS_API_KEY"]
    r = c.post("/v1/ws/proj/exec", json={"argv": [PY, "-c", "1"], "env": {"LD_PRELOAD": "x"}})
    assert r.status_code == 400


def test_exec_timeout_kills(svc):
    c, _ = svc
    t0 = time.monotonic()
    r = c.post("/v1/ws/proj/exec", json={"argv": [PY, "-c", "import time; time.sleep(30)"], "timeout_s": 1.5}).json()
    assert r["timed_out"] is True and r["error"] == "timeout"
    assert time.monotonic() - t0 < 15


def test_destructive_command_needs_approval(svc):
    c, cfg = svc
    (cfg.workspace_root / "proj" / "junk").mkdir()
    cmd = {"shell": "rm -rf junk" if os.name != "nt" else "rmdir /s /q junk"}
    r = c.post("/v1/ws/proj/exec", json=cmd)
    assert r.status_code == 409 and r.json()["error"] == "approval_required"
    aid = r.json()["approval"]["id"]
    assert (cfg.workspace_root / "proj" / "junk").exists()
    # approval for a different command does not transfer
    c.post(f"/v1/approvals/{aid}", json={"decision": "approve"})
    other = c.post("/v1/ws/proj/exec", json={"shell": "git push origin main", "approval_id": aid})
    assert other.status_code == 409
    r = c.post("/v1/ws/proj/exec", json={**cmd, "approval_id": aid})
    assert r.status_code == 200 and r.json()["exit_code"] == 0
    assert not (cfg.workspace_root / "proj" / "junk").exists()
    # single use
    assert c.post("/v1/ws/proj/exec", json={**cmd, "approval_id": aid}).status_code == 409


def test_denied_approval_never_runs(svc):
    c, _ = svc
    r = c.post("/v1/ws/proj/exec", json={"shell": "git reset --hard"})
    aid = r.json()["approval"]["id"]
    assert c.post(f"/v1/approvals/{aid}", json={"decision": "deny"}).json()["status"] == "denied"
    assert c.post("/v1/ws/proj/exec", json={"shell": "git reset --hard", "approval_id": aid}).status_code == 409


def test_outside_path_in_command_needs_approval(svc):
    c, _ = svc
    r = c.post("/v1/ws/proj/exec", json={"argv": [PY, "../other/script.py"]})
    assert r.status_code == 409
    assert any("outside the workspace" in x for x in r.json()["approval"]["reasons"])


def test_delete_needs_approval(svc):
    c, cfg = svc
    c.put("/v1/ws/proj/file", json={"path": "a.txt", "content": "x"})
    r = c.delete("/v1/ws/proj/file", params={"path": "a.txt"})
    assert r.status_code == 409
    aid = r.json()["approval"]["id"]
    c.post(f"/v1/approvals/{aid}", json={"decision": "approve"})
    assert c.delete("/v1/ws/proj/file", params={"path": "a.txt", "approval_id": aid}).status_code == 200
    assert not (cfg.workspace_root / "proj" / "a.txt").exists()


def test_background_process_and_http_check(svc):
    c, _ = svc
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    c.put("/v1/ws/proj/file", json={"path": "index.html", "content": "<h1>hi from dev server</h1>"})
    b = c.post("/v1/ws/proj/processes", json={"argv": [PY, "-m", "http.server", str(port), "--bind", "127.0.0.1"]}).json()
    try:
        ok = None
        for _ in range(40):
            ok = c.post("/v1/http-check", json={"port": port, "path": "/index.html"}).json()
            if ok.get("ok"):
                break
            time.sleep(0.25)
        assert ok["ok"] and ok["status"] == 200 and "hi from dev server" in ok["body_head"]
        assert c.get(f"/v1/ws/proj/processes/{b['id']}").json()["running"] is True
    finally:
        stopped = c.delete(f"/v1/ws/proj/processes/{b['id']}").json()
    assert stopped["running"] is False


def test_audit_log_records_actions_without_token(svc):
    c, cfg = svc
    c.post("/v1/ws/proj/exec", json={"argv": [PY, "-c", "print(1)"]})
    c.get("/v1/workspaces", headers={"Authorization": "Bearer nope"})
    text = (cfg.state_dir / "audit.jsonl").read_text()
    assert '"exec_start"' in text and '"exec_end"' in text and '"auth_failed"' in text
    assert TOKEN not in text


def test_state_dir_inside_workspace_refused(tmp_path):
    cfg = ExecConfig(workspace_root=tmp_path, state_dir=tmp_path / "state")
    with pytest.raises(SystemExit):
        create_app(cfg, token=TOKEN)
