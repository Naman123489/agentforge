"""Database endpoints (/api/v1/db/*). Credentials are write-only: requests may carry a credential, responses never do."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from engine.db import catalog, design
from engine.db.service import DatabaseService, DBServiceError
from engine.secrets_store import SecretError

from .state import RunRecord


class ConnectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    adapter: str
    environment: Literal["development", "staging", "production"] = "development"
    config: dict = Field(default_factory=dict)
    credential: str | None = Field(default=None, max_length=8192)  # token, or "env:VAR_NAME"


class ConnectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    environment: Literal["development", "staging", "production"] | None = None
    config: dict | None = None
    credential: str | None = Field(default=None, max_length=8192)


class SQLBody(BaseModel):
    sql: str = Field(min_length=1, max_length=200_000)
    max_rows: int = Field(200, ge=1, le=1000)


class MigrationBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    sql: str = Field(min_length=1, max_length=200_000)
    confirm_token: str | None = None


class RecommendBody(BaseModel):
    requirements: str = Field(min_length=3, max_length=20_000)


class DesignBody(BaseModel):
    run_id: str
    dialect: Literal["postgres", "sqlite"] = "postgres"


class VerifyBody(BaseModel):
    authorize_write: bool = False


def build_db_router(svc: DatabaseService, get_run, ApiError) -> APIRouter:
    r = APIRouter(prefix="/db")

    def call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except DBServiceError as e:
            code = {404: "not_found", 409: "conflict", 422: "validation_error"}.get(e.status, "upstream_error")
            raise ApiError(e.status, code, str(e)) from None
        except SecretError as e:
            raise ApiError(422, "validation_error", str(e)) from None

    @r.get("/adapters")
    def adapters():
        return {"adapters": catalog.ADAPTERS}

    @r.post("/recommend")
    def recommend(body: RecommendBody):
        return catalog.recommend(body.requirements)

    @r.post("/design")
    def design_from_run(body: DesignBody):
        """Schema + migration SQL (with RLS) derived from a run's API contract, to review and then apply."""
        rec: RunRecord = get_run(body.run_id)
        p = rec.workspace / "contract" / "openapi.yaml"
        if not p.is_file():
            raise ApiError(404, "not_found", "The run has no API contract.")
        import yaml
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return {"tables": design.tables_from_contract(raw), "sql": design.migration_sql(raw, body.dialect),
                "dialect": body.dialect}

    @r.get("/connections")
    def list_connections():
        return {"items": svc.list()}

    @r.post("/connections", status_code=201)
    def create(body: ConnectionCreate):
        return call(svc.create, body.name, body.adapter, body.config, body.credential, body.environment)

    @r.patch("/connections/{cid}")
    def update(cid: str, body: ConnectionUpdate):
        return call(svc.update, cid, body.name, body.config, body.credential, body.environment)

    @r.delete("/connections/{cid}", status_code=204)
    def delete(cid: str):
        call(svc.delete, cid)

    @r.post("/connections/{cid}/test")
    def test(cid: str):
        return call(svc.test, cid)

    @r.get("/connections/{cid}/schema")
    def schema(cid: str):
        return call(svc.inspect, cid)

    @r.post("/connections/{cid}/query")
    def query(cid: str, body: SQLBody):
        return call(svc.query, cid, body.sql, body.max_rows)

    @r.post("/connections/{cid}/migrations/plan")
    def plan(cid: str, body: SQLBody):
        return call(svc.plan_migration, cid, body.sql)

    @r.post("/connections/{cid}/migrations/apply")
    def apply(cid: str, body: MigrationBody):
        return call(svc.apply_migration, cid, body.name, body.sql, body.confirm_token)

    @r.get("/connections/{cid}/migrations")
    def migrations(cid: str):
        return call(svc.migrations, cid)

    @r.get("/connections/{cid}/types")
    def types(cid: str):
        return call(svc.types, cid)

    @r.post("/connections/{cid}/verify")
    def verify(cid: str, body: VerifyBody):
        return call(svc.verify_crud, cid, body.authorize_write)

    return r
