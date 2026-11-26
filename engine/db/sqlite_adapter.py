"""SQLite adapter (stdlib). Used for generated apps' databases and local development databases.

Paths are confined to allowed roots (the server's data folder): the API can never open an arbitrary file.
Reads run on a read-only connection (mode=ro URI), so a read can never change the database.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .base import (
    AdapterError,
    Column,
    DatabaseAdapter,
    ForeignKey,
    QueryResult,
    SchemaSnapshot,
    Table,
)


class SQLiteAdapter(DatabaseAdapter):
    kind = "sqlite"
    dialect = "sqlite"

    def __init__(self, path: str | Path, allowed_roots: list[Path]):
        p = Path(path).expanduser().resolve()
        if not any(p.is_relative_to(Path(r).resolve()) for r in allowed_roots):
            raise AdapterError("the SQLite file must be inside the AgentForge data folder")
        if p.suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
            raise AdapterError("the SQLite file must end in .db, .sqlite or .sqlite3")
        self.path = p

    def _ro(self) -> sqlite3.Connection:
        if not self.path.exists():
            raise AdapterError(f"database file not found: {self.path.name}")
        return sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=5)

    def _rw(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.path, timeout=5)

    def test(self) -> dict:
        if not self.path.exists():
            return {"ok": True, "detail": "new database (the file is created on the first migration)",
                    "server_version": sqlite3.sqlite_version}
        with self._ro() as c:
            c.execute("select 1").fetchone()
        return {"ok": True, "detail": f"{self.path.name} readable", "server_version": sqlite3.sqlite_version}

    def inspect(self) -> SchemaSnapshot:
        snap = SchemaSnapshot(adapter=self.kind,
                              inspected_at=datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"))
        if not self.path.exists():
            return snap
        with self._ro() as c:
            names = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name not like "
                                             "'sqlite_%' order by name")]
            for n in names:
                q = n.replace('"', '""')
                cols = [Column(name=r[1], type=r[2] or "", nullable=not r[3], default=r[4], primary_key=bool(r[5]))
                        for r in c.execute(f'pragma table_info("{q}")')]
                fks = [ForeignKey(column=r[3], ref_table=r[2], ref_column=r[4] or "id")
                       for r in c.execute(f'pragma foreign_key_list("{q}")')]
                idx = [r[1] for r in c.execute(f'pragma index_list("{q}")')]
                count = c.execute(f'select count(*) from "{q}"').fetchone()[0]
                snap.tables.append(Table(schema_name="main", name=n, columns=cols, foreign_keys=fks, indexes=idx,
                                         row_estimate=count))
        return snap

    def query(self, sql: str, max_rows: int = 200) -> QueryResult:
        try:
            with self._ro() as c:
                cur = c.execute(sql)
                rows = cur.fetchmany(max_rows + 1)
                cols = [d[0] for d in cur.description or []]
        except sqlite3.Error as e:
            raise AdapterError(f"sqlite: {e}") from None
        return QueryResult(columns=cols, rows=[list(r) for r in rows[:max_rows]], row_count=min(len(rows), max_rows),
                           truncated=len(rows) > max_rows)

    def execute_write(self, sql: str) -> QueryResult:
        try:
            with self._rw() as c:
                cur = c.execute(sql)
                rows = cur.fetchall() if cur.description else []
                return QueryResult(columns=[d[0] for d in cur.description or []], rows=[list(r) for r in rows],
                                   row_count=cur.rowcount if cur.rowcount >= 0 else len(rows))
        except sqlite3.Error as e:
            raise AdapterError(f"sqlite: {e}") from None

    def apply_migration(self, name: str, sql: str) -> dict:
        """All statements in one transaction: a failing statement leaves the database unchanged."""
        c = self._rw()
        c.isolation_level = None  # explicit transaction control (DDL included)
        try:
            c.execute("begin")
            from .migrations import split_statements
            for s in split_statements(sql):
                c.execute(s)
            c.execute("commit")
        except sqlite3.Error as e:
            c.execute("rollback")
            raise AdapterError(f"migration rolled back: {e}") from None
        finally:
            c.close()
        return {"applied": True, "name": name}

    def generate_types(self) -> str:
        ts = {"INTEGER": "number", "REAL": "number", "NUMERIC": "number", "TEXT": "string", "BLOB": "Uint8Array",
              "BOOLEAN": "boolean"}
        out = ["// Generated by AgentForge from the live SQLite schema."]
        for t in self.inspect().tables:
            name = "".join(p.title() for p in t.name.split("_"))
            out.append(f"export interface {name}Row {{")
            for col in t.columns:
                base = next((v for k, v in ts.items() if k in col.type.upper()), "string")
                out.append(f"  {col.name}: {base}{' | null' if col.nullable and not col.primary_key else ''};")
            out.append("}")
        return "\n".join(out) + "\n"

    def capabilities(self) -> list[str]:
        return ["inspect", "query", "migrations", "types", "crud_verify"]
