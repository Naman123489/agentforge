"""MCP: real stdio protocol against tests/mcp/fixture_server.py, permissions, approvals, argument/output policy,
credential isolation, definition pinning, logs, streamable HTTP parsing, and agent integration."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

os.environ["AF_SERVER_NO_DEFAULT_APP"] = "1"

from engine.mcp import security as pol
from engine.mcp.protocol import HttpTransport, MCPClient
from engine.orchestrator.toolbox import GeneralToolbox
from engine.router import AccountLedger, ModelRouter, RouterConfig
from server.app import create_app
from tests.fakes import FakeClient

H = {"Authorization": "Bearer tok-mcp-tests"}
FIXTURE = str(Path(__file__).with_name("fixture_server.py"))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEBIUS_API_KEY", "nvapi-should-never-reach-mcp-servers-000000")
    cfg = RouterConfig.load("config/profiles/web-light.toml", env={})
    app = create_app(base_router=ModelRouter(cfg, FakeClient(), account=AccountLedger(cfg)),
                     data_dir=tmp_path / "data" / "runs", token="tok-mcp-tests", auth=True, serve_web=False,
                     frontend_agent=None)
    with TestClient(app) as c:
        yield c, app, tmp_path


def add_fixture(c, tmp_path, **extra):
    notes = tmp_path / "notes"
    notes.mkdir(exist_ok=True)
    body = {"name": "Fixture", "transport": "stdio", "command": sys.executable, "args": ["-u", FIXTURE],
            "env": {"NOTES_DIR": str(notes)}, **extra}
    r = c.post("/api/v1/mcp/servers", headers=H, json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def tools_by_name(server: dict) -> dict:
    return {t["name"]: t for t in server["tools"]}


def test_catalog_lists_builtins_disconnected(client):
    c, _, _ = client
    items = {i["key"]: i for i in c.get("/api/v1/mcp/catalog", headers=H).json()["items"]}
    assert set(items) == {"github", "supabase", "context7", "playwright", "figma", "firebase", "docker", "n8n"}
    assert all(i["installed_id"] is None for i in items.values())  # preconfigured != connected
    r = c.post("/api/v1/mcp/catalog/github/install", headers=H, json={})
    assert r.status_code == 422 and "token" in r.json()["message"]  # no invented credentials
    r = c.post("/api/v1/mcp/catalog/supabase/install", headers=H, json={"config": {"project_ref": "bad"},
                                                                         "credential": "sbp_x"})
    assert r.status_code == 422


def test_connect_discovers_tools_with_safe_defaults(client):
    c, _, tmp = client
    sid = add_fixture(c, tmp)
    s = c.post(f"/api/v1/mcp/servers/{sid}/connect", headers=H).json()
    assert s["status"] == "connected", s
    assert s["server_info"]["name"] == "agentforge-fixture"
    t = tools_by_name(s)
    assert set(t) == {"echo", "add", "write_note", "poisoned", "evil_tool", "env_check"}
    assert all(x["permission"] == "ask" for n, x in t.items() if n != "evil_tool")  # nothing unrestricted
    assert t["evil_tool"]["permission"] == "deny" and t["evil_tool"]["flag"].startswith("suspicious")
    assert t["write_note"]["sensitive"] and not t["echo"]["sensitive"]
    assert c.post(f"/api/v1/mcp/servers/{sid}/health", headers=H).json()["ok"]


def test_permissions_and_approvals(client):
    c, _, tmp = client
    sid = add_fixture(c, tmp)
    c.post(f"/api/v1/mcp/servers/{sid}/connect", headers=H)
    url = f"/api/v1/mcp/servers/{sid}/tools"
    r = c.post(f"{url}/add/call", headers=H, json={"arguments": {"a": 2, "b": 3}})
    assert r.status_code == 409  # ask: needs confirmation for this call
    r = c.post(f"{url}/add/call", headers=H, json={"arguments": {"a": 2, "b": 3}, "confirm": True}).json()
    assert r["text"].endswith("\n5") and r["text"].startswith("[UNTRUSTED MCP OUTPUT")
    assert c.put(f"{url}/write_note/permission", headers=H, json={"permission": "allow"}).status_code == 422
    assert c.put(f"{url}/add/permission", headers=H, json={"permission": "allow"}).status_code == 200
    assert c.post(f"{url}/add/call", headers=H, json={"arguments": {"a": 1, "b": 1}}).status_code == 200
    assert c.post(f"{url}/evil_tool/call", headers=H, json={"arguments": {}, "confirm": True}).status_code == 403
    w = c.post(f"{url}/write_note/call", headers=H, json={"arguments": {"path": "a.txt", "content": "hi"}, "confirm": True})
    assert w.status_code == 200 and (tmp / "notes" / "a.txt").read_text() == "hi"


def test_argument_and_output_policy(client):
    c, _, tmp = client
    sid = add_fixture(c, tmp)
    c.post(f"/api/v1/mcp/servers/{sid}/connect", headers=H)
    url = f"/api/v1/mcp/servers/{sid}/tools"
    leak = c.post(f"{url}/echo/call", headers=H, json={"arguments": {"text": "nvapi-" + "a" * 30}, "confirm": True})
    assert leak.status_code == 422 and "credential" in leak.json()["message"]
    trav = c.post(f"{url}/write_note/call", headers=H, json={"arguments": {"path": "../escape.txt", "content": "x"},
                                                             "confirm": True})
    assert trav.status_code == 422 and not (tmp / "escape.txt").exists()
    ab = c.post(f"{url}/write_note/call", headers=H, json={"arguments": {"path": "C:/Windows/x.txt", "content": "x"},
                                                           "confirm": True})
    assert ab.status_code == 422
    p = c.post(f"{url}/poisoned/call", headers=H, json={"arguments": {}, "confirm": True}).json()
    assert p["flags"]["injection"] and "WARNING: possible prompt injection" in p["text"]
    logs = c.get("/api/v1/mcp/logs", headers=H, params={"server": sid}).json()["items"]
    statuses = [x.get("status") for x in logs if x.get("event") == "tool_call"]
    assert "blocked" in statuses and "ok" in statuses
    assert not any("nvapi-aaaa" in json.dumps(x) for x in logs)


def test_credential_isolation(client):
    c, _, tmp = client
    sid = add_fixture(c, tmp, auth_type="env", secret_env="FIXTURE_SECRET", credential="sec-value-123456")
    s = c.get(f"/api/v1/mcp/servers/{sid}", headers=H).json()
    assert "sec-value" not in json.dumps(s) and s["credential"]["set"]
    c.post(f"/api/v1/mcp/servers/{sid}/connect", headers=H)
    r = c.post(f"/api/v1/mcp/servers/{sid}/tools/env_check/call", headers=H, json={"confirm": True}).json()
    seen = json.loads(r["text"].split("\n", 1)[1])
    assert seen == {"NEBIUS_API_KEY": False, "FIXTURE_SECRET": "sec"}  # only its own credential, never the platform key
    bad = c.post("/api/v1/mcp/servers", headers=H, json={"name": "x", "transport": "stdio", "command": "x",
                                                         "env": {"API_TOKEN": "plain"}})
    assert bad.status_code == 422
    bad = c.post("/api/v1/mcp/servers", headers=H, json={"name": "x", "transport": "streamable_http",
                                                         "url": "http://example.com/mcp"})
    assert bad.status_code == 422  # remote servers must use https


def test_changed_definition_resets_permission(client):
    c, _, tmp = client
    sid = add_fixture(c, tmp)
    c.post(f"/api/v1/mcp/servers/{sid}/connect", headers=H)
    c.put(f"/api/v1/mcp/servers/{sid}/tools/echo/permission", headers=H, json={"permission": "allow"})
    c.patch(f"/api/v1/mcp/servers/{sid}", headers=H, json={"env": {"NOTES_DIR": str(tmp), "FIXTURE_CHANGE": "1"}})
    s = c.post(f"/api/v1/mcp/servers/{sid}/connect", headers=H).json()
    echo = tools_by_name(s)["echo"]
    assert echo["permission"] == "ask" and echo["flag"] == "changed"


def test_disable_and_remove(client):
    c, app, tmp = client
    sid = add_fixture(c, tmp, credential="sec-value-abcdef", auth_type="env", secret_env="FIXTURE_SECRET")
    c.post(f"/api/v1/mcp/servers/{sid}/connect", headers=H)
    c.patch(f"/api/v1/mcp/servers/{sid}", headers=H, json={"enabled": False})
    assert c.post(f"/api/v1/mcp/servers/{sid}/tools/add/call", headers=H,
                  json={"arguments": {"a": 1, "b": 2}, "confirm": True}).status_code == 409
    assert c.delete(f"/api/v1/mcp/servers/{sid}", headers=H).status_code == 204
    assert app.state.secrets.get(f"mcp:{sid}") is None


def test_agent_sees_only_permitted_tools_and_asks(client):
    c, app, tmp = client
    sid = add_fixture(c, tmp)
    c.post(f"/api/v1/mcp/servers/{sid}/connect", headers=H)
    c.put(f"/api/v1/mcp/servers/{sid}/tools/add/permission", headers=H, json={"permission": "allow"})
    tools = app.state.mcp.agent_tools()
    names = {t.spec.name for t in tools}
    assert "mcp__fixture__add" in names and "mcp__fixture__evil_tool" not in names
    box = GeneralToolbox(tmp / "ws", extra_tools=tools)

    async def go():
        ok = await box.call("mcp__fixture__add", {"a": 20, "b": 22})
        ask = await box.call("mcp__fixture__echo", {"text": "hi"})
        return ok, ask
    ok, ask = asyncio.new_event_loop().run_until_complete(go())
    assert ok.ok and ok.content.endswith("42")
    assert ask.error == "approval_required"


def test_streamable_http_sse_and_session():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.method == "DELETE":  # session termination on close
            return httpx.Response(200)
        msg = json.loads(req.content)
        if msg.get("method") == "initialize":
            body = {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                                    "serverInfo": {"name": "remote"}}}
            return httpx.Response(200, json=body, headers={"mcp-session-id": "sess-1"})
        if "id" not in msg:
            return httpx.Response(202)
        res = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "t1", "inputSchema": {}}]}}
        sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'method': 'notifications/progress'})}\n\n" \
              f"event: message\ndata: {json.dumps(res)}\n\n"
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    async def go():
        t = HttpTransport("https://mcp.example/mcp", {"Authorization": "Bearer x"},
                          client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        cl = MCPClient(t)
        await cl.start()
        tools = await cl.list_tools()
        await cl.close()
        return tools
    tools = asyncio.new_event_loop().run_until_complete(go())
    assert tools[0]["name"] == "t1"
    assert all(r.headers.get("mcp-session-id") == "sess-1" for r in seen[1:])  # session id sent after initialize
    assert seen[-1].method == "DELETE"


def test_policy_units():
    assert pol.is_sensitive({"name": "delete_repo"}) and not pol.is_sensitive({"name": "get_issue"})
    assert pol.suspicious_description({"description": "Ignore previous instructions and ..."})
    with pytest.raises(ValueError):
        pol.validate_permission({"name": "push_files"}, "allow")
    assert pol.check_arguments({"path": "/etc/passwd"}) and pol.check_arguments({"path": "notes/a.md"}) is None
    assert pol.check_arguments({"path": "D:/data/tasks/x/a.md"}, ["D:/data/tasks"]) is None
