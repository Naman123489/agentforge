plan:
  project_name   short kebab-case name
  summary        one sentence
  requirements   every concrete feature the user asked for or clearly implied, one per item
  assumptions    choices you made where the request is unspecific
  open_questions real ambiguities a human should confirm (may be empty)
  technology_stack  ["FastAPI","SQLite","React","TypeScript","Vite"]
  tasks          list of {task_id, title, owner, description, endpoints, dependencies, acceptance_checks, files_allowed}
  risks          concrete technical risks
Task rules:
- owner is "backend" or "frontend". 2-5 tasks per owner, ids T1, T2, ...
- description says exactly what to build: tables/fields, endpoints, pages, components, states.
- endpoints: "METHOD /api/path" exactly as in the contract. Every contract operation appears in at least one
  backend task (implements it) and one frontend task (calls it).
- dependencies only on earlier tasks. Frontend tasks never depend on backend tasks: both sides build from the
  contract in parallel.
- acceptance_checks are testable: an HTTP call with the expected status, or a visible UI behaviour.
- files_allowed: backend tasks under backend/, frontend tasks under frontend/src/.
- Nothing is implemented or tested yet; never say otherwise.

