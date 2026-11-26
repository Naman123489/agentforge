---
name: software-dev
description: General software development workflow.
triggers: code,implement,feature,build,app,project,refactor
---

## Core rules
- Read the relevant files before changing them; follow the existing style.
- Make small changes and check each one (run it, test it).
- Prefer editing over rewriting whole files.
- Finish with a verify_command that proves the result.

## Guidance
Understand the request, locate the code (list_files, search_files), change the minimum, run the project's checks, then summarise what changed and how it was verified.
