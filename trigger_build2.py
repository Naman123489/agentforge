import urllib.request
import json

url = "http://localhost:8000/api/v1/runs"
payload = {
    "prompt": """Build "TaskFlow" — a team task and project management SaaS dashboard.

The user wants a full-stack web app where teams can organize work. It must include:

## 1. Technology Stack
- Backend: FastAPI + SQLite + Python
- Frontend: React 19 + TypeScript + Vite + Tailwind CSS
- Authentication: Bearer token auth (register/login required)
- Database: SQLite with SQLAlchemy-style models

## 2. Features (Backend)

### Authentication
- POST /api/auth/register — create account (username, email, password)
- POST /api/auth/login — returns {token, username}
- POST /api/auth/logout — invalidate token
- GET /api/auth/me — get current user profile (requires bearer token)

### Projects (all require bearer token)
- GET /api/projects — list user's projects
- POST /api/projects — create project (name, description, color, owner)
- GET /api/projects/{id} — get project details with task count
- PUT /api/projects/{id} — update project
- DELETE /api/projects/{id} — delete project (cascades to tasks)

### Tasks (all require bearer token)
- GET /api/tasks — list tasks with optional filters (?project_id=, ?status=, ?priority=)
- POST /api/tasks — create task (title, description, status, priority, due_date, project_id, assignee_id)
- GET /api/tasks/{id} — get task details
- PUT /api/tasks/{id} — update task
- DELETE /api/tasks/{id} — delete task

### Dashboard Stats
- GET /api/stats/summary — total tasks, completed, overdue, by priority

## 3. Features (Frontend)

- Landing page with login/register forms
- Dashboard showing task stats (cards with counts), recent tasks, overdue alerts
- Project board: list projects, create/edit/delete, view project detail
- Task board: Kanban-style view with To Do / In Progress / Done columns
- Task detail modal: edit title, description, status, priority, due date, assignee
- Dark theme by default, toggle to light
- Responsive layout (desktop + mobile)
- All API calls go through a typed client generated from the contract
- No placeholder UI, no TODOs, no empty handlers

## 4. Requirements
- Every protected endpoint must return 401 without a valid bearer token
- Register/Login must not require a token
- All paths under /api/
- Use enum for task status (todo, in_progress, done) and priority (low, medium, high)
- Use ISO date strings for due dates
- Include pytest tests for all backend endpoints
- Include frontend tests where applicable

## 5. Design
- Clean, modern interface inspired by Linear/Notion
- Dark charcoal background with accent colors
- Smooth transitions and micro-interactions
- Glassmorphism used selectively
""",
    "options": {
        "enable_deploy_agent": False,
        "enable_preview": True,
        "run_e2e_tests": True,
        "visibility": "private"
    },
    "budget": {
        "max_tokens": 5000000,
        "max_cost_usd": 10.0,
        "max_premium_cost_usd": 3.0,
        "max_wall_time_seconds": 7200,
        "max_retries_per_stage": 3
    }
}

req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer aCleOYxc67_tUdRd4gIdgPNXBjCV2gOO"})
resp = urllib.request.urlopen(req, timeout=30)
result = json.loads(resp.read().decode())
print(json.dumps(result, indent=2))
