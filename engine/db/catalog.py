"""Database catalogue and recommendation. Supabase is first-class but never forced: the recommendation follows the
project's requirements. Adapters marked available=False are listed honestly (planned, not implemented)."""

from __future__ import annotations

ADAPTERS = [
    {"key": "supabase", "name": "Supabase", "kind": "Postgres + Auth + Storage + Realtime", "available": True,
     "auth": "Personal access token (Management API)", "config": ["project_ref"],
     "capabilities": ["inspect", "sql", "migrations", "rls", "types", "auth settings", "storage", "edge functions",
                      "advisors", "CRUD verification"],
     "docs": "https://supabase.com/docs/reference/api/introduction"},
    {"key": "sqlite", "name": "SQLite", "kind": "Embedded SQL (generated apps' default)", "available": True,
     "auth": "none (file inside the AgentForge data folder)", "config": ["path"],
     "capabilities": ["inspect", "sql", "migrations", "types", "CRUD verification"],
     "docs": "https://www.sqlite.org/docs.html"},
    {"key": "postgres", "name": "PostgreSQL", "kind": "SQL", "available": False,
     "reason": "needs a Postgres driver (psycopg) that AgentForge does not install yet", "config": ["host", "database"],
     "docs": "https://www.postgresql.org/docs/"},
    {"key": "neon", "name": "Neon", "kind": "Serverless Postgres (branching)", "available": False,
     "reason": "planned: Neon API adapter", "config": ["project_id"], "docs": "https://neon.tech/docs"},
    {"key": "mysql", "name": "MySQL", "kind": "SQL", "available": False, "reason": "needs a MySQL driver",
     "config": ["host", "database"], "docs": "https://dev.mysql.com/doc/"},
    {"key": "mongodb_atlas", "name": "MongoDB Atlas", "kind": "Document database", "available": False,
     "reason": "planned: Atlas Data API / driver adapter", "config": ["cluster"],
     "docs": "https://www.mongodb.com/docs/atlas/"},
    {"key": "firebase", "name": "Firebase (Firestore)", "kind": "Document database + Auth", "available": False,
     "reason": "planned: Firebase Admin adapter", "config": ["project_id"], "docs": "https://firebase.google.com/docs"},
    {"key": "prisma", "name": "Prisma", "kind": "ORM / migrations (on top of a SQL database)", "available": False,
     "reason": "ORM layer for generated Node backends (not used by the FastAPI template)", "config": [],
     "docs": "https://www.prisma.io/docs"},
    {"key": "drizzle", "name": "Drizzle", "kind": "ORM / migrations (on top of a SQL database)", "available": False,
     "reason": "ORM layer for generated Node backends (not used by the FastAPI template)", "config": [],
     "docs": "https://orm.drizzle.team/docs/overview"},
]

SIGNALS = {
    "supabase": ["auth", "login", "sign up", "signup", "realtime", "live", "storage", "upload", "file", "image", "row level",
                 "multi-user", "team", "postgres", "sql", "relational", "report", "dashboard"],
    "firebase": ["offline", "mobile", "push notification", "android", "ios", "document", "chat"],
    "mongodb_atlas": ["document", "schemaless", "json documents", "flexible schema", "catalog", "events log"],
    "neon": ["branch", "preview environment", "serverless postgres", "scale to zero"],
    "sqlite": ["prototype", "demo", "single user", "local", "offline desktop", "embedded", "small"],
}


def recommend(requirements: str) -> dict:
    """Rules-based: score each option by requirement signals; explain the choice and the runner-up."""
    text = (requirements or "").lower()
    scores = {k: sum(1 for w in words if w in text) for k, words in SIGNALS.items()}
    scores["supabase"] += 1 if any(w in text for w in ("user", "account")) else 0
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0] != "supabase"))
    best, runner = ranked[0], ranked[1]
    if best[1] == 0:
        best = ("sqlite", 0)
    why = {
        "supabase": "relational data with users, auth, row-level security, storage and realtime in one managed service",
        "firebase": "mobile/offline-first documents with built-in auth and sync",
        "mongodb_atlas": "flexible document data without a fixed schema",
        "neon": "serverless Postgres with database branches per environment",
        "sqlite": "a small single-node app or prototype: zero setup, one file (AgentForge's generated-app default)",
    }
    available = {a["key"]: a["available"] for a in ADAPTERS}
    return {"recommended": best[0], "reason": why[best[0]], "available_in_agentforge": available.get(best[0], False),
            "runner_up": runner[0] if runner[1] else None, "scores": scores,
            "note": "A recommendation only; you choose the database. Supabase is not required."}
