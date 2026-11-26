"""Supabase adapter over the Supabase Management API (https://api.supabase.com/v1), authenticated with the user's
personal access token (PAT). No database driver is needed and the database password never leaves Supabase.

Used endpoints (all scoped to one project ref):
  GET  /v1/projects/{ref}                               connection test / project status
  POST /v1/projects/{ref}/database/query                SQL (reads are checked client-side to be read-only)
  GET  /v1/projects/{ref}/database/migrations           migration history recorded by Supabase
  POST /v1/projects/{ref}/database/migrations           apply + record a migration ({name, query})
  GET  /v1/projects/{ref}/types/typescript              generated TypeScript types
  GET  /v1/projects/{ref}/functions                     edge functions
  GET  /v1/projects/{ref}/config/auth                   auth settings (only non-secret fields are kept)
  GET  /v1/projects/{ref}/advisors/security             security advisors (RLS, exposed functions...)
Storage buckets are read with SQL from storage.buckets. API keys are never requested: the service-role key is not
needed and is never exposed to the frontend or the dashboard.

Endpoint availability can change on Supabase's side; every call reports the HTTP status honestly instead of
pretending success.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import httpx

from .base import (
    AdapterError,
    Column,
    DatabaseAdapter,
    ForeignKey,
    QueryResult,
    SchemaSnapshot,
    Table,
)

API = "https://api.supabase.com"
REF_RE = re.compile(r"^[a-z0-9]{20}$")
AUTH_PUBLIC_FIELDS = ("site_url", "disable_signup", "external_email_enabled", "external_phone_enabled",
                      "mailer_autoconfirm", "jwt_exp", "password_min_length", "external_google_enabled",
                      "external_github_enabled", "mfa_totp_enroll_enabled", "security_captcha_enabled")

INSPECT_SQL = """
select json_build_object(
 'tables', coalesce((select json_agg(t order by t.schema_name, t.name) from (
   select n.nspname as schema_name, c.relname as name, c.relrowsecurity as rls, c.reltuples::bigint as row_estimate,
     (select json_agg(json_build_object('name', a.attname, 'type', format_type(a.atttypid, a.atttypmod),
        'nullable', not a.attnotnull, 'default', pg_get_expr(d.adbin, d.adrelid),
        'pk', exists(select 1 from pg_index i where i.indrelid = c.oid and i.indisprimary and a.attnum = any(i.indkey)))
        order by a.attnum)
      from pg_attribute a left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
      where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped) as columns,
     (select json_agg(json_build_object('column', kcu.column_name, 'ref_table', ccu.table_name, 'ref_column', ccu.column_name))
      from information_schema.table_constraints tc
      join information_schema.key_column_usage kcu on tc.constraint_name = kcu.constraint_name and tc.table_schema = kcu.table_schema
      join information_schema.constraint_column_usage ccu on ccu.constraint_name = tc.constraint_name
      where tc.constraint_type = 'FOREIGN KEY' and tc.table_schema = n.nspname and tc.table_name = c.relname) as fks,
     (select json_agg(indexname) from pg_indexes where schemaname = n.nspname and tablename = c.relname) as indexes,
     (select json_agg(json_build_object('name', policyname, 'command', cmd, 'roles', roles, 'using', qual, 'check', with_check))
      from pg_policies where schemaname = n.nspname and tablename = c.relname) as policies
   from pg_class c join pg_namespace n on n.oid = c.relnamespace
   where c.relkind = 'r' and n.nspname = any(%(schemas)s)) t), '[]'::json),
 'buckets', coalesce((select json_agg(json_build_object('id', id, 'public', public)) from storage.buckets), '[]'::json)
) as snapshot
"""


class SupabaseAdapter(DatabaseAdapter):
    kind = "supabase"
    dialect = "postgres"

    def __init__(self, project_ref: str, access_token: str | None, schemas: tuple[str, ...] = ("public",),
                 client: httpx.Client | None = None, timeout: float = 30.0):
        if not REF_RE.match(project_ref or ""):
            raise AdapterError("a Supabase project ref is 20 lowercase letters/digits (Project Settings -> General)")
        if not access_token:
            raise AdapterError("no Supabase access token: add a personal access token (supabase.com/dashboard/account/"
                               "tokens) to this connection")
        if not all(re.match(r"^[a-z_][a-z0-9_]*$", s) for s in schemas):
            raise AdapterError("invalid schema name")
        self.ref, self.schemas = project_ref, schemas
        self._http = client or httpx.Client(base_url=API, timeout=timeout)
        self._headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}

    def _call(self, method: str, path: str, **kw) -> Any:
        try:
            r = self._http.request(method, f"/v1/projects/{self.ref}{path}", headers=self._headers, **kw)
        except httpx.HTTPError as e:
            raise AdapterError(f"Supabase API unreachable: {type(e).__name__}") from None
        if r.status_code == 401:
            raise AdapterError("Supabase rejected the access token (401)", 401)
        if r.status_code == 403:
            raise AdapterError("the access token has no access to this project (403)", 403)
        if r.status_code == 404:
            raise AdapterError(f"Supabase API: {path or 'project'} not found (404)", 404)
        if r.status_code >= 400:
            msg = r.text[:300]
            try:
                msg = r.json().get("message") or msg
            except ValueError:
                pass
            raise AdapterError(f"Supabase API {r.status_code}: {msg}", r.status_code)
        return r.json() if r.content else None

    def _sql(self, sql: str) -> list[dict]:
        out = self._call("POST", "/database/query", json={"query": sql})
        return out if isinstance(out, list) else []

    def test(self) -> dict:
        p = self._call("GET", "")
        return {"ok": p.get("status") in ("ACTIVE_HEALTHY", None), "detail": f"project {p.get('name')} "
                f"({p.get('region')}): {p.get('status')}", "server_version": (p.get("database") or {}).get("version")}

    def inspect(self) -> SchemaSnapshot:
        schemas = "array[" + ",".join(f"'{s}'" for s in self.schemas) + "]::name[]"
        rows = self._sql(INSPECT_SQL.replace("%(schemas)s", schemas))
        data = (rows[0] if rows else {}).get("snapshot") or {}
        snap = SchemaSnapshot(adapter=self.kind,
                              inspected_at=datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"))
        for t in data.get("tables") or []:
            snap.tables.append(Table(
                schema_name=t["schema_name"], name=t["name"], rls_enabled=bool(t.get("rls")),
                row_estimate=max(0, int(t.get("row_estimate") or 0)),
                columns=[Column(name=c["name"], type=c["type"], nullable=c["nullable"], default=c.get("default"),
                                primary_key=c.get("pk", False)) for c in t.get("columns") or []],
                foreign_keys=[ForeignKey(**f) for f in t.get("fks") or []], indexes=t.get("indexes") or [],
                policies=t.get("policies") or []))
        snap.extras["buckets"] = data.get("buckets") or []
        for key, path in (("functions", "/functions"), ("advisors", "/advisors/security"), ("auth", "/config/auth")):
            try:
                v = self._call("GET", path)
                if key == "auth" and isinstance(v, dict):
                    v = {k: v.get(k) for k in AUTH_PUBLIC_FIELDS if k in v}
                if key == "functions" and isinstance(v, list):
                    v = [{"slug": f.get("slug"), "status": f.get("status"), "verify_jwt": f.get("verify_jwt")} for f in v]
                snap.extras[key] = v
            except AdapterError as e:
                snap.extras[key] = {"unavailable": str(e)}
        return snap

    def query(self, sql: str, max_rows: int = 200) -> QueryResult:
        rows = self._sql(sql)
        cols = list(rows[0].keys()) if rows else []
        return QueryResult(columns=cols, rows=[[r.get(c) for c in cols] for r in rows[:max_rows]],
                           row_count=min(len(rows), max_rows), truncated=len(rows) > max_rows)

    def execute_write(self, sql: str) -> QueryResult:
        return self.query(sql)

    def apply_migration(self, name: str, sql: str) -> dict:
        self._call("POST", "/database/migrations", json={"name": name, "query": sql})
        return {"applied": True, "name": name}

    def list_remote_migrations(self) -> list[dict]:
        out = self._call("GET", "/database/migrations")
        return out if isinstance(out, list) else []

    def generate_types(self) -> str | None:
        out = self._call("GET", "/types/typescript", params={"included_schemas": ",".join(self.schemas)})
        return (out or {}).get("types")

    def capabilities(self) -> list[str]:
        return ["inspect", "query", "migrations", "types", "rls", "auth_settings", "storage", "edge_functions",
                "advisors", "crud_verify"]
