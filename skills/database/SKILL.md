---
name: database
description: SQL and ORMs.
triggers: database,sql,sqlite,postgres,migration,orm,sqlalchemy,query,schema
---

## Core rules
- Never drop or truncate data without explicit approval.
- Use migrations when the project has them.
- Use parameterised queries, never string-built SQL.

## Guidance
Test against a throwaway database file or schema.
