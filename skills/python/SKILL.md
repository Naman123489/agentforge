---
name: python
description: Python projects.
triggers: python,pip,pytest,venv,.py,django,fastapi
---

## Core rules
- Use `python -m pip` and `python -m pytest` so the right interpreter runs.
- Create a venv only if the project uses one (look for requirements.txt/pyproject.toml).
- Read the full traceback; the last frame in project code is usually the cause.

## Guidance
Run the narrowest failing test first (pytest path::name -q), then the full suite.
