---
name: frontend
description: React/TypeScript/Vite frontend work.
triggers: react,frontend,ui,vite,typescript,tsx,css,component,page
---

## Core rules
- Check package.json scripts before running anything.
- Install deps with the lockfile's tool (npm ci / npm install).
- Verify with the typecheck/build script, and http_get the dev server.
- Never leave a dev server running when you finish unless asked.

## Guidance
Start dev servers with start_process, poll process_output until it prints the URL, then http_get the port.
