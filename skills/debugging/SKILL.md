---
name: debugging
description: Find and fix bugs from evidence.
triggers: bug,fix,error,fail,crash,broken,traceback,exception,debug,wrong
---

## Core rules
- Reproduce first: run the failing command or test and read the output.
- Form one hypothesis, check it by reading code, then change one thing.
- Re-run the same command to confirm the fix; then run the wider suite.

## Guidance
Do not guess-edit repeatedly; if a fix fails twice, re-read the error and the code path.
