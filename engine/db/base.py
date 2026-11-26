"""Database adapter contract. Every adapter inspects before it changes anything, runs reads by default, and applies
schema changes only as recorded migrations that passed the safety analysis (engine/db/migrations.py)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field


class Column(BaseModel):
    name: str
    type: str
    nullable: bool = True
    default: str | None = None
    primary_key: bool = False


class ForeignKey(BaseModel):
    column: str
    ref_table: str
    ref_column: str


class Table(BaseModel):
    schema_name: str = "public"
    name: str
    columns: list[Column] = Field(default_factory=list)
    foreign_keys: list[ForeignKey] = Field(default_factory=list)
    indexes: list[str] = Field(default_factory=list)
    rls_enabled: bool | None = None  # None = not applicable (SQLite)
    policies: list[dict] = Field(default_factory=list)
    row_estimate: int | None = None


class SchemaSnapshot(BaseModel):
    adapter: str
    tables: list[Table] = Field(default_factory=list)
    extras: dict[str, Any] = Field(default_factory=dict)  # buckets, functions, auth settings, advisors...
    inspected_at: str = ""


class QueryResult(BaseModel):
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False


class AdapterError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class DatabaseAdapter(ABC):
    kind: str = "base"
    dialect: str = "postgres"  # sql dialect used for generated migrations

    @abstractmethod
    def test(self) -> dict: ...

    @abstractmethod
    def inspect(self) -> SchemaSnapshot: ...

    @abstractmethod
    def query(self, sql: str, max_rows: int = 200) -> QueryResult: ...

    @abstractmethod
    def execute_write(self, sql: str) -> QueryResult: ...

    @abstractmethod
    def apply_migration(self, name: str, sql: str) -> dict: ...

    def list_remote_migrations(self) -> list[dict]:
        return []

    def generate_types(self) -> str | None:
        return None

    def capabilities(self) -> list[str]:
        return ["inspect", "query", "migrations"]
