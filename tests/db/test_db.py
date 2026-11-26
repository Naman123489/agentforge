"""Database ecosystem: migration safety, SQLite end-to-end through the API, Supabase adapter request shapes
(MockTransport; a live Supabase project needs the user's token and is verified separately)."""

from __future__ import annotations

import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient

os.environ["AF_SERVER_NO_DEFAULT_APP"] = "1"

from engine.db import catalog, design
from engine.db.base import AdapterError
from engine.db.migrations import analyze, is_read_only, split_statements
from engine.db.supabase_adapter import SupabaseAdapter
from engine.router import AccountLedger, ModelRouter, RouterConfig
from server.app import create_app
from tests.fakes import FakeClient

H = {"Authorization": "Bearer tok-db-tests"}
REF = "abcdefghijklmnopqrst"
CONTRACT = {
    "openapi": "3.1.0", "info": {"title": "x", "version": "1"}, "paths": {},
    "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}, "schemas": {
        "Project": {"type": "object", "required": ["id", "name"], "properties": {
            "id": {"type": "integer"}, "name": {"type": "string"},
            "status": {"type": "string", "enum": ["open", "done"]}}},
        "Task": {"type": "object", "required": ["id", "title", "project_id"], "properties": {
            "id": {"type": "integer"}, "title": {"type": "string"}, "project_id": {"type": "integer"},
            "due": {"type": "string", "format": "date-time"}}},
        "TaskCreate": {"type": "object", "properties": {"title": {"type": "string"}}}}}}


def test_statement_split_and_read_only():
    assert split_statements("select ';'; -- x;\n select 2; /* ; */") == ["select ';'", "select 2"]
    assert split_statements("create function f() returns int as $$ select 1; $$ language sql; select 1") == [
        "create function f() returns int as $$ select 1; $$ language sql", "select 1"]
    assert is_read_only("select * from t; with a as (select 1) select * from a")
    assert not is_read_only("with d as (delete from t returning *) select * from d")
    assert not is_read_only("select 1; drop table t")


def test_destructive_detection_and_rls_lint():
    a = analyze("drop table users; delete from t; update t set a=1; alter table t drop column x; "
                "delete from t where id = 1; create table notes (id int); "
                "create policy p on notes for select using (true)")
    reasons = " ".join(a.reasons())
    assert a.destructive and a.confirm_token
    for w in ("drops data", "DELETE without WHERE", "UPDATE without WHERE", "drops a column"):
        assert w in reasons
    assert sum("DELETE without WHERE" in r for r in a.reasons()) == 1  # the WHERE delete is fine
    assert any("without ENABLE ROW LEVEL SECURITY" in w for w in a.warnings)
    assert any("allows every row" in w for w in a.warnings)
    safe = analyze("create table t (id int); alter table t enable row level security;")
    assert not safe.destructive and not safe.warnings and safe.confirm_token is None


def test_design_from_contract_has_relations_and_owner_rls():
    sql = design.migration_sql(CONTRACT, "postgres")
    assert "create table if not exists projects" in sql and "create table if not exists tasks" in sql
    assert "project_id bigint references projects (id) on delete cascade" in sql
    assert "check (status in ('open', 'done'))" in sql and "due timestamptz" in sql
    assert sql.count("enable row level security") == 2 and "auth.uid()" in sql
    assert "task_creates" not in sql  # request schemas are not tables
    a = analyze(sql)
    assert not a.destructive and not a.warnings


def test_recommendation_is_requirement_driven():
    assert catalog.recommend("A team app with user accounts, file uploads and realtime updates")["recommended"] == "supabase"
    assert catalog.recommend("An offline mobile chat app with push notification")["recommended"] == "firebase"
    assert catalog.recommend("tiny single user prototype")["recommended"] == "sqlite"


@pytest.fixture()
def client(tmp_path):
    cfg = RouterConfig.load("config/profiles/web-light.toml", env={})
    base = ModelRouter(cfg, FakeClient(), account=AccountLedger(cfg))
    app = create_app(base_router=base, data_dir=tmp_path / "data" / "runs", token="tok-db-tests", auth=True,
                     serve_web=False, frontend_agent=None)
    return TestClient(app), tmp_path / "data"


def test_sqlite_workflow_through_the_api(client):
    c, data = client
    r = c.post("/api/v1/db/connections", headers=H, json={"name": "local", "adapter": "sqlite",
                                                           "config": {"path": "db/sqlite/app.db"}})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert c.post(f"/api/v1/db/connections/{cid}/test", headers=H).json()["ok"]
    sql = design.migration_sql(CONTRACT, "sqlite", owner_scoped=False)
    plan = c.post(f"/api/v1/db/connections/{cid}/migrations/plan", headers=H, json={"sql": sql}).json()
    assert plan["requires_confirmation"] is False
    ap = c.post(f"/api/v1/db/connections/{cid}/migrations/apply", headers=H, json={"name": "init", "sql": sql})
    assert ap.status_code == 200, ap.text
    schema = c.get(f"/api/v1/db/connections/{cid}/schema", headers=H).json()
    tables = {t["name"]: t for t in schema["tables"]}
    assert set(tables) == {"projects", "tasks"}
    assert tables["tasks"]["foreign_keys"][0]["ref_table"] == "projects"
    q = c.post(f"/api/v1/db/connections/{cid}/query", headers=H, json={"sql": "select count(*) as n from tasks"}).json()
    assert q["columns"] == ["n"] and q["rows"] == [[0]]
    w = c.post(f"/api/v1/db/connections/{cid}/query", headers=H, json={"sql": "delete from tasks"})
    assert w.status_code == 422  # writes never run through the query endpoint
    assert "interface TasksRow" in c.get(f"/api/v1/db/connections/{cid}/types", headers=H).json()["content"]
    # destructive migration: refused without the token for this exact SQL, applied with it
    drop = "drop table tasks"
    refused = c.post(f"/api/v1/db/connections/{cid}/migrations/apply", headers=H, json={"name": "drop", "sql": drop})
    assert refused.status_code == 409 and "confirmation" in refused.json()["message"]
    p2 = c.post(f"/api/v1/db/connections/{cid}/migrations/plan", headers=H, json={"sql": drop}).json()
    wrong = c.post(f"/api/v1/db/connections/{cid}/migrations/apply", headers=H,
                   json={"name": "drop", "sql": drop + "; drop table projects", "confirm_token": p2["confirm_token"]})
    assert wrong.status_code == 409  # a token is bound to the exact SQL
    ok = c.post(f"/api/v1/db/connections/{cid}/migrations/apply", headers=H,
                json={"name": "drop", "sql": drop, "confirm_token": p2["confirm_token"]})
    assert ok.status_code == 200
    hist = c.get(f"/api/v1/db/connections/{cid}/migrations", headers=H).json()["local"]
    assert [h["name"] for h in hist] == ["init", "drop"] and hist[1]["destructive"]
    assert (data / "db" / cid / "migrations" / "0001_init.sql").is_file()
    # CRUD verification needs explicit authorisation
    assert c.post(f"/api/v1/db/connections/{cid}/verify", headers=H, json={}).status_code == 409
    v = c.post(f"/api/v1/db/connections/{cid}/verify", headers=H, json={"authorize_write": True}).json()
    assert v["verified"] and all(s["passed"] for s in v["steps"]), v
    after = {t["name"] for t in c.get(f"/api/v1/db/connections/{cid}/schema", headers=H).json()["tables"]}
    assert not any(n.startswith("af_verify_") for n in after)


def test_sqlite_path_confinement(client):
    c, _ = client
    for bad in ("../outside.db", "C:/Windows/x.db", "/etc/x.db"):
        r = c.post("/api/v1/db/connections", headers=H, json={"name": "x", "adapter": "sqlite", "config": {"path": bad}})
        assert r.status_code == 422


def test_credentials_are_write_only(client):
    c, _ = client
    secret = "sbp_" + "0123456789abcdef" * 2 + "01234567"
    r = c.post("/api/v1/db/connections", headers=H, json={"name": "prod", "adapter": "supabase",
                                                           "environment": "production",
                                                           "config": {"project_ref": REF}, "credential": secret})
    assert r.status_code == 201
    assert secret not in r.text and r.json()["credential"] == {"set": True, "source": "stored", "hint": "…4567"}
    assert secret not in c.get("/api/v1/db/connections", headers=H).text
    borrowed = c.post("/api/v1/db/connections", headers=H, json={"name": "x", "adapter": "supabase", "config": {
        "project_ref": REF}, "credential": "env:NEBIUS_API_KEY"})
    assert borrowed.status_code == 422  # platform keys cannot be borrowed
    assert c.post("/api/v1/db/connections", headers=H, json={"name": "x", "adapter": "mongodb_atlas"}).status_code == 422


class Recorder:
    def __init__(self, routes):
        self.routes, self.seen = routes, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        status, body = self.routes.get(f"{request.method} {request.url.path}", (404, {"message": "not found"}))
        return httpx.Response(status, json=body)


def supa(routes):
    rec = Recorder(routes)
    client = httpx.Client(base_url="https://api.supabase.com", transport=httpx.MockTransport(rec))
    return SupabaseAdapter(REF, "sbp_test_token_value", client=client), rec


def test_supabase_adapter_request_shapes():
    p = f"/v1/projects/{REF}"
    snapshot = {"snapshot": {"tables": [{"schema_name": "public", "name": "notes", "rls": False, "row_estimate": -1,
                                         "columns": [{"name": "id", "type": "bigint", "nullable": False, "pk": True}],
                                         "fks": None, "indexes": ["notes_pkey"], "policies": None}],
                             "buckets": [{"id": "avatars", "public": False}]}}
    ad, rec = supa({f"GET {p}": (200, {"name": "demo", "region": "eu", "status": "ACTIVE_HEALTHY"}),
                    f"POST {p}/database/query": (200, [snapshot]),
                    f"GET {p}/functions": (200, [{"slug": "hello", "status": "ACTIVE", "verify_jwt": True}]),
                    f"GET {p}/advisors/security": (200, {"lints": []}),
                    f"GET {p}/config/auth": (200, {"site_url": "http://x", "jwt_secret": "never-returned"}),
                    f"POST {p}/database/migrations": (200, {}),
                    f"GET {p}/types/typescript": (200, {"types": "export type Json = string"})})
    assert ad.test()["ok"]
    snap = ad.inspect()
    assert snap.tables[0].rls_enabled is False and snap.tables[0].row_estimate == 0
    assert snap.extras["auth"] == {"site_url": "http://x"}  # secrets in the auth config are dropped
    assert snap.extras["buckets"][0]["id"] == "avatars"
    ad.apply_migration("init", "create table t (id int)")
    mig = next(r for r in rec.seen if r.url.path.endswith("/database/migrations"))
    assert json.loads(mig.content) == {"name": "init", "query": "create table t (id int)"}
    assert ad.generate_types().startswith("export type")
    assert all(r.headers["authorization"] == "Bearer sbp_test_token_value" for r in rec.seen)
    assert not any("api-keys" in r.url.path for r in rec.seen)  # never asks for the service-role key


def test_supabase_errors_are_reported_not_hidden():
    ad, _ = supa({f"GET /v1/projects/{REF}": (401, {"message": "bad token"})})
    with pytest.raises(AdapterError) as e:
        ad.test()
    assert "401" in str(e.value)
    with pytest.raises(AdapterError):
        SupabaseAdapter("short", "tok")
    with pytest.raises(AdapterError):
        SupabaseAdapter(REF, None)
