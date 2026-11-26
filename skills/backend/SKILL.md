---
name: backend
description: HTTP APIs and services (FastAPI, Flask, Express).
triggers: api,backend,fastapi,flask,express,endpoint,server,rest
---

## Core rules
- Keep request/response shapes stable unless asked to change them.
- Add or update a test for every endpoint you touch.
- Start servers with start_process, then check them with http_get.

## Guidance
Validate inputs, return proper status codes, and keep secrets out of code and logs.
