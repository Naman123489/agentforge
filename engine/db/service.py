"""Database connections and the DB workflow:
requirements -> recommendation -> schema design -> migration (analysed, confirmed if destructive, recorded) ->
connect -> inspect -> types -> CRUD verification -> report.

Connections are stored without secrets (data/db/connections.json); credentials live in the SecretStore and are only
read server-side when an adapter is built. Production connections additionally require confirmation for every
migration, not only destructive ones.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from engine.secrets_store import SecretStore

from .base import AdapterError, DatabaseAdapter
from .catalog import ADAPTERS
from .migrations import MigrationHistory, analyze, is_read_only, token_for
from .sqlite_adapter import SQLiteAdapter
from .supabase_adapter import SupabaseAdapter


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Connection(BaseModel):
    id: str
    name: str = Field(min_length=1, max_length=80)
    adapter: Literal["supabase", "sqlite"]
    environment: Literal["development", "staging", "production"] = "development"
    config: dict = Field(default_factory=dict)  # non-secret: project_ref, schemas, path
    secret_ref: str | None = None
    created_at: str = Field(default_factory=_now)
    last_test: dict | None = None
    last_inspect: dict | None = None


class DBServiceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class DatabaseService:
    def __init__(self, data_root: Path, secrets_store: SecretStore, supabase_client_factory=None):
        self.root = Path(data_root) / "db"
        self.file = self.root / "connections.json"
        self.secrets = secrets_store
        self.allowed_sqlite_roots = [Path(data_root)]
        self._client_factory = supabase_client_factory  # tests inject an httpx.Client with a MockTransport
        self._lock = threading.Lock()

    # ---- storage ---------------------------------------------------------------------------------
    def _load(self) -> dict[str, Connection]:
        try:
            raw = json.loads(self.file.read_text(encoding="utf-8")) if self.file.is_file() else []
        except (OSError, ValueError):
            raw = []
        return {c["id"]: Connection.model_validate(c) for c in raw}

    def _save(self, conns: dict[str, Connection]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps([c.model_dump() for c in conns.values()], indent=1), encoding="utf-8")
        os.replace(tmp, self.file)

    def public(self, c: Connection) -> dict:
        d = c.model_dump(exclude={"secret_ref"})
        d["credential"] = self.secrets.describe(c.secret_ref)
        d["history"] = MigrationHistory(self.root / c.id / "migrations").entries()[-20:]
        return d

    def list(self) -> list[dict]:
        return [self.public(c) for c in self._load().values()]

    def get(self, cid: str) -> Connection:
        c = self._load().get(cid)
        if c is None:
            raise DBServiceError(404, f"No database connection {cid}.")
        return c

    def create(self, name: str, adapter: str, config: dict, credential: str | None, environment: str) -> dict:
        if adapter not in ("supabase", "sqlite"):
            avail = next((a for a in ADAPTERS if a["key"] == adapter), None)
            raise DBServiceError(422, f"{adapter}: not available in AgentForge yet"
                                      + (f" ({avail['reason']})" if avail and avail.get("reason") else ""))
        cfg = self._clean_config(adapter, config)
        cid = "db_" + secrets.token_hex(5)
        c = Connection(id=cid, name=name, adapter=adapter, environment=environment, config=cfg)  # type: ignore[arg-type]
        if credential:
            c.secret_ref = f"db:{cid}"
            self.secrets.put(c.secret_ref, credential)
        with self._lock:
            conns = self._load()
            conns[cid] = c
            self._save(conns)
        return self.public(c)

    def update(self, cid: str, name: str | None = None, config: dict | None = None, credential: str | None = None,
               environment: str | None = None) -> dict:
        with self._lock:
            conns = self._load()
            c = conns.get(cid)
            if c is None:
                raise DBServiceError(404, f"No database connection {cid}.")
            if name:
                c.name = name
            if environment:
                c.environment = environment  # type: ignore[assignment]
            if config is not None:
                c.config = self._clean_config(c.adapter, config)
            if credential:
                c.secret_ref = c.secret_ref or f"db:{cid}"
                self.secrets.put(c.secret_ref, credential)
            self._save(conns)
        return self.public(c)

    def delete(self, cid: str) -> None:
        """Removes the connection and its stored credential. Never touches the database itself."""
        with self._lock:
            conns = self._load()
            c = conns.pop(cid, None)
            if c is None:
                raise DBServiceError(404, f"No database connection {cid}.")
            self.secrets.delete(c.secret_ref)
            self._save(conns)

    def _clean_config(self, adapter: str, cfg: dict) -> dict:
        if adapter == "supabase":
            ref = str(cfg.get("project_ref", "")).strip()
            if not re.match(r"^[a-z0-9]{20}$", ref):
                raise DBServiceError(422, "project_ref must be the 20-character Supabase project reference")
            schemas = [s for s in cfg.get("schemas", ["public"]) if re.match(r"^[a-z_][a-z0-9_]*$", str(s))] or ["public"]
            return {"project_ref": ref, "schemas": schemas}
        rel = str(cfg.get("path", "")).strip().replace("\\", "/")
        if not rel or rel.startswith("/") or ":" in rel or ".." in rel.split("/"):
            raise DBServiceError(422, "path must be relative to the AgentForge data folder, e.g. db/sqlite/app.db or "
                                      "runs/<run>/project/backend/app.db")
        return {"path": rel}

    # ---- adapters --------------------------------------------------------------------------------
    def adapter(self, c: Connection) -> DatabaseAdapter:
        try:
            if c.adapter == "supabase":
                client = self._client_factory() if self._client_factory else None
                return SupabaseAdapter(c.config["project_ref"], self.secrets.get(c.secret_ref),
                                       tuple(c.config.get("schemas") or ["public"]), client=client)
            return SQLiteAdapter(self.allowed_sqlite_roots[0] / c.config["path"], self.allowed_sqlite_roots)
        except AdapterError as e:
            raise DBServiceError(409, str(e)) from None

    def _guard(self, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except AdapterError as e:
            raise DBServiceError(502 if (e.status or 0) >= 500 else 409, self.secrets.redact(str(e))) from None

    def _stamp(self, cid: str, field: str, value: dict) -> None:
        with self._lock:
            conns = self._load()
            if cid in conns:
                setattr(conns[cid], field, value)
                self._save(conns)

    def test(self, cid: str) -> dict:
        c = self.get(cid)
        try:
            res = {**self.adapter(c).test(), "at": _now()}
        except (DBServiceError, AdapterError) as e:
            res = {"ok": False, "detail": self.secrets.redact(str(e)), "at": _now()}
        self._stamp(cid, "last_test", res)
        return res

    def inspect(self, cid: str) -> dict:
        c = self.get(cid)
        snap = self._guard(self.adapter(c).inspect).model_dump()
        rls_off = [f"{t['schema_name']}.{t['name']}" for t in snap["tables"] if t.get("rls_enabled") is False]
        open_policies = [f"{t['name']}: {p.get('name')}" for t in snap["tables"] for p in t.get("policies") or []
                         if str(p.get("using") or "").strip().lower() in ("true", "(true)")]
        snap["lint"] = {"tables_without_rls": rls_off, "policies_allowing_all_rows": open_policies}
        self._stamp(cid, "last_inspect", {"at": snap["inspected_at"], "tables": len(snap["tables"]),
                                          "tables_without_rls": len(rls_off)})
        return snap

    def query(self, cid: str, sql: str, max_rows: int = 200) -> dict:
        if not is_read_only(sql):
            raise DBServiceError(422, "Only read-only statements (SELECT / WITH / EXPLAIN) run here. Schema or data "
                                      "changes go through a migration, which is analysed and recorded.")
        c = self.get(cid)
        return self._guard(self.adapter(c).query, sql, max_rows).model_dump()

    # ---- migrations ------------------------------------------------------------------------------
    def plan_migration(self, cid: str, sql: str) -> dict:
        c = self.get(cid)
        a = analyze(sql, tuple(c.config.get("schemas") or ["public"]) if c.adapter == "supabase" else ("__none__",))
        needs_confirm = a.destructive or c.environment == "production"
        return {"analysis": a.model_dump(exclude={"confirm_token"}), "requires_confirmation": needs_confirm,
                "confirm_token": token_for(sql) if needs_confirm else None,
                "reasons": a.reasons() + (["production connection: every migration is confirmed"]
                                          if c.environment == "production" else [])}

    def apply_migration(self, cid: str, name: str, sql: str, confirm_token: str | None) -> dict:
        c = self.get(cid)
        plan = self.plan_migration(cid, sql)
        if plan["requires_confirmation"] and confirm_token != plan["confirm_token"]:
            raise DBServiceError(409, "This migration needs explicit confirmation: " + "; ".join(plan["reasons"])
                                 + ". Review it and apply again with the confirm_token from the plan.")
        hist = MigrationHistory(self.root / cid / "migrations")
        from .migrations import MigrationAnalysis
        analysis = MigrationAnalysis.model_validate(plan["analysis"])
        try:
            res = self.adapter(c).apply_migration(name, sql)
        except AdapterError as e:
            entry = hist.record(name, sql, "failed", self.secrets.redact(str(e)), analysis)
            raise DBServiceError(409, f"Migration failed and was recorded as {entry['file']}: "
                                      f"{self.secrets.redact(str(e))}") from None
        entry = hist.record(name, sql, "applied", "", analysis)
        return {**res, "history_entry": entry, "warnings": analysis.warnings}

    def migrations(self, cid: str) -> dict:
        c = self.get(cid)
        local = MigrationHistory(self.root / cid / "migrations").entries()
        try:
            remote = self.adapter(c).list_remote_migrations()
            remote_err = None
        except (AdapterError, DBServiceError) as e:
            remote, remote_err = [], self.secrets.redact(str(e))
        return {"local": local, "remote": remote, "remote_error": remote_err}

    def types(self, cid: str) -> dict:
        c = self.get(cid)
        text = self._guard(self.adapter(c).generate_types)
        return {"language": "typescript", "content": text or ""}

    # ---- verification -----------------------------------------------------------------------------
    def verify_crud(self, cid: str, authorize_write: bool) -> dict:
        """Create a scratch table, insert/select/update/delete a row, drop it. Needs explicit write authorisation.
        Every step's result is reported; the scratch table is dropped even if a step fails."""
        if not authorize_write:
            raise DBServiceError(409, "CRUD verification writes to the database (a temporary af_verify_* table that is "
                                      "dropped afterwards). Confirm with authorize_write=true.")
        c = self.get(cid)
        ad = self.adapter(c)
        t = "af_verify_" + secrets.token_hex(4)
        pg = ad.dialect == "postgres"
        steps = [("create", f"create table {t} (id {'bigint generated by default as identity' if pg else 'integer'} "
                            f"primary key, label text not null)"),
                 ("insert", f"insert into {t} (label) values ('alpha')" + (" returning id" if pg else "")),
                 ("select", f"select label from {t} where label = 'alpha'"),
                 ("update", f"update {t} set label = 'beta' where label = 'alpha'"),
                 ("verify_update", f"select label from {t} where label = 'beta'"),
                 ("delete", f"delete from {t} where label = 'beta'"),
                 ("verify_delete", f"select count(*) as n from {t}")]
        out, ok = [], True
        try:
            for name, sql in steps:
                try:
                    r = ad.query(sql) if name.startswith(("select", "verify")) else ad.execute_write(sql)
                    passed = True
                    if name == "select":
                        passed = bool(r.rows) and r.rows[0][0] == "alpha"
                    elif name == "verify_update":
                        passed = bool(r.rows) and r.rows[0][0] == "beta"
                    elif name == "verify_delete":
                        passed = bool(r.rows) and int(r.rows[0][0]) == 0
                    out.append({"step": name, "passed": passed})
                    ok &= passed
                except AdapterError as e:
                    out.append({"step": name, "passed": False, "error": self.secrets.redact(str(e))[:300]})
                    ok = False
                    break
        finally:
            try:
                ad.execute_write(f"drop table if exists {t}")
                out.append({"step": "cleanup", "passed": True})
            except AdapterError as e:
                out.append({"step": "cleanup", "passed": False, "error": self.secrets.redact(str(e))[:300]})
        return {"verified": ok, "table": t, "steps": out, "at": _now()}
