---
name: testing
description: Writing and running tests.
triggers: test,tests,pytest,jest,vitest,coverage,unit,spec
---

## Core rules
- Find the existing test command (package.json, pyproject, Makefile) before inventing one.
- Report real results: quote the pass/fail counts from the output.
- A task with tests is done only when they pass; use the test command as verify_command.

## Guidance
Add a regression test for each bug you fix.
