"""Migration safety analysis and local migration history.

analyze(sql)  splits statements (quote/comment aware), classifies them, and flags:
    destructive   DROP TABLE/SCHEMA/COLUMN/INDEX/POLICY, TRUNCATE, DELETE or UPDATE without WHERE, ALTER COLUMN TYPE,
                  RENAME (breaks clients), DISABLE ROW LEVEL SECURITY, GRANT ALL / to anon
    rls           a CREATE TABLE in an exposed schema (public) without ENABLE ROW LEVEL SECURITY in the same
                  migration; policies USING (true) / WITH CHECK (true) for anon or authenticated users
A destructive migration needs an explicit confirmation token tied to the exact SQL (sha256), so an approval cannot be
reused for different SQL. History: <data>/db/<connection>/migrations/<seq>_<name>.sql + history.json.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

READ_ONLY = re.compile(r"^\s*(select|with|explain|show|values|table|pragma\s+(table_info|index_list|foreign_key_list))\b", re.IGNORECASE)
WRITE_IN_WITH = re.compile(r"\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke)\b", re.IGNORECASE)

RULES: list[tuple[str, re.Pattern, str]] = [
    ("drop_table", re.compile(r"^\s*drop\s+(table|schema|database|view|materialized\s+view)\b", re.IGNORECASE), "drops data"),
    ("drop_column", re.compile(r"\balter\s+table\b.*\bdrop\s+(column\b|(?!constraint|policy)\w)", re.IGNORECASE | re.DOTALL), "drops a column"),
    ("truncate", re.compile(r"^\s*truncate\b", re.IGNORECASE), "deletes every row"),
    ("delete_all", re.compile(r"^\s*delete\s+from\s+[\w.\"]+\s*(returning\b.*)?$", re.IGNORECASE | re.DOTALL), "DELETE without WHERE"),
    ("update_all", re.compile(r"^\s*update\s+[\w.\"]+\s+set\b(?!.*\bwhere\b)", re.IGNORECASE | re.DOTALL), "UPDATE without WHERE"),
    ("alter_type", re.compile(r"\balter\s+column\s+\w+\s+(set\s+data\s+)?type\b", re.IGNORECASE), "changes a column type"),
    ("rename", re.compile(r"\brename\s+(to|column)\b", re.IGNORECASE), "renames an object clients may use"),
    ("drop_index_policy", re.compile(r"^\s*drop\s+(index|policy|function|trigger|type)\b", re.IGNORECASE), "drops an object"),
    ("disable_rls", re.compile(r"\bdisable\s+row\s+level\s+security\b", re.IGNORECASE), "turns off row-level security"),
    ("grant_wide", re.compile(r"\bgrant\s+all\b|\bgrant\b.*\bto\s+(anon|public)\b", re.IGNORECASE | re.DOTALL), "broad privileges"),
]


class StatementInfo(BaseModel):
    sql: str
    kind: str
    destructive: list[str] = Field(default_factory=list)


class MigrationAnalysis(BaseModel):
    statements: list[StatementInfo]
    destructive: bool
    warnings: list[str] = Field(default_factory=list)
    sha256: str
    confirm_token: str | None = None  # required to apply when destructive

    def reasons(self) -> list[str]:
        return [f"{s.kind}: {r}" for s in self.statements for r in s.destructive]


def split_statements(sql: str) -> list[str]:
    out, buf, i, n = [], [], 0, len(sql)
    quote: str | None = None
    while i < n:
        c = sql[i]
        if quote:
            buf.append(c)
            if quote == "$$" and sql.startswith("$$", i):
                buf.append("$")
                i += 2
                quote = None
                continue
            if c == quote and quote != "$$":
                quote = None
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j
            continue
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        elif sql.startswith("$$", i):
            quote = "$$"
            buf.append("$$")
            i += 2
            continue
        elif c in ("'", '"'):
            quote = c
            buf.append(c)
        elif c == ";":
            s = "".join(buf).strip()
            if s:
                out.append(s)
            buf = []
        else:
            buf.append(c)
        i += 1
    s = "".join(buf).strip()
    if s:
        out.append(s)
    return out


def is_read_only(sql: str) -> bool:
    stmts = split_statements(sql)
    return bool(stmts) and all(READ_ONLY.match(s) and not (s.lower().lstrip().startswith("with") and WRITE_IN_WITH.search(s))
                               for s in stmts)


def token_for(sql: str) -> str:
    return "confirm-" + hashlib.sha256(sql.strip().encode()).hexdigest()[:16]


def analyze(sql: str, exposed_schemas: tuple[str, ...] = ("public",)) -> MigrationAnalysis:
    stmts = []
    created: list[str] = []
    rls_on: set[str] = set()
    warnings: list[str] = []
    for s in split_statements(sql):
        kind = (s.split(None, 2)[0] + " " + (s.split(None, 2)[1] if len(s.split()) > 1 else "")).lower().strip()
        bad = [why for _, rx, why in RULES if rx.search(s)]
        stmts.append(StatementInfo(sql=s, kind=kind, destructive=bad))
        m = re.match(r"^\s*create\s+table\s+(if\s+not\s+exists\s+)?([\w.\"]+)", s, re.IGNORECASE)
        if m:
            created.append(m.group(2).replace('"', ""))
        m = re.match(r"^\s*alter\s+table\s+(only\s+)?([\w.\"]+)\s+enable\s+row\s+level\s+security", s, re.IGNORECASE)
        if m:
            rls_on.add(m.group(2).replace('"', ""))
        if re.match(r"^\s*create\s+policy\b", s, re.IGNORECASE) and re.search(r"\b(using|with\s+check)\s*\(\s*true\s*\)", s, re.IGNORECASE):
            warnings.append(f"policy allows every row: {s[:120]}")
    for t in created:
        schema, _, name = t.rpartition(".")
        if (schema or "public") in exposed_schemas and t not in rls_on and name not in rls_on \
                and f"public.{name}" not in rls_on:
            warnings.append(f"table {t} is created in an exposed schema without ENABLE ROW LEVEL SECURITY")
    destructive = any(st.destructive for st in stmts)
    a = MigrationAnalysis(statements=stmts, destructive=destructive, warnings=warnings,
                          sha256=hashlib.sha256(sql.strip().encode()).hexdigest())
    if destructive:
        a.confirm_token = token_for(sql)
    return a


class MigrationHistory:
    def __init__(self, root: Path):
        self.dir = Path(root)
        self.file = self.dir / "history.json"

    def entries(self) -> list[dict]:
        try:
            return json.loads(self.file.read_text(encoding="utf-8")) if self.file.is_file() else []
        except (OSError, ValueError):
            return []

    def record(self, name: str, sql: str, status: str, detail: str = "", analysis: MigrationAnalysis | None = None) -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        hist = self.entries()
        seq = len(hist) + 1
        safe = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")[:60] or "migration"
        fname = f"{seq:04d}_{safe}.sql"
        (self.dir / fname).write_text(sql.strip() + "\n", encoding="utf-8")
        entry = {"seq": seq, "name": name, "file": fname, "sha256": hashlib.sha256(sql.strip().encode()).hexdigest(),
                 "status": status, "detail": detail[:500], "destructive": bool(analysis and analysis.destructive),
                 "warnings": analysis.warnings if analysis else [],
                 "at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")}
        hist.append(entry)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(hist, indent=1), encoding="utf-8")
        os.replace(tmp, self.file)
        return entry
