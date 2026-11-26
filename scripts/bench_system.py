"""End-to-end benchmark of the whole AgentForge system through the real API (planner, backend and frontend agents,
deterministic reviewer, visual QA), with a hard spending guard.

    .venv/Scripts/python scripts/bench_system.py --budget 7     # needs the API on :8000 and data/platform_token.txt
    .venv/Scripts/python scripts/bench_system.py --collect      # only re-collect metrics from finished runs

15 apps in 3 tiers, launched round-robin (easy, medium, hard, ...) so a budget stop still covers every tier. Nothing is
judged by a model: every metric comes from the run record, the reviewer's checks, the visual QA browser
measurements, and an independent re-run of each finished app's tests and build. Results: data/bench_system/.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "http://localhost:8000/api/v1"
OUT = ROOT / "data" / "bench_system"

TASKS = [  # (id, tier, prompt)
    ("todo", "easy", "A to-do list: users sign up and log in, add tasks with a title and optional due date, mark them "
                     "done, delete them, and filter by done or open."),
    ("contacts", "medium", "A contacts manager: users sign up and log in, add contacts with name, email, phone, company "
                           "and notes, edit and delete them, search by name or company, and mark favourites."),
    ("ecommerce", "hard", "An online store: a product catalogue with categories, search and product pages; a shopping "
                          "cart with quantities; checkout that creates an order (no real payment); and an order history "
                          "for logged-in users."),
    ("bookmarks", "easy", "A bookmark manager: users log in, save links with title, URL and tags, edit and delete them, "
                          "and filter by tag."),
    ("kanban", "medium", "A project management tool: users log in, create projects, add tasks with title, assignee, due "
                         "date and status (todo, doing, done), see them on a board grouped by status, and move tasks "
                         "between columns."),
    ("saas-dashboard", "hard", "A SaaS analytics dashboard: users sign up and log in, create projects, record events "
                               "(name, numeric value, timestamp) for a project, and see a dashboard with totals per day "
                               "for the last 14 days, the top 5 event names and a filterable event list."),
    ("recipes", "easy", "A recipe box: users log in, add recipes with title, ingredients, steps and cooking time in "
                        "minutes, view, edit and delete them, and search by title."),
    ("event-booking", "medium", "An event booking app: users sign up and log in, create events with title, date, venue "
                                "and capacity, browse upcoming events, book seats (never beyond capacity), cancel "
                                "bookings and see their own bookings."),
    ("finance", "hard", "A personal finance tracker: users log in, record expenses with amount, category and date, see "
                        "monthly totals per category as a bar chart and a 6-month trend line chart, and delete expenses."),
    ("habits", "easy", "A habit tracker: users log in, create habits, check them off for a day, and see the current "
                       "streak for each habit."),
    ("smart-notes", "medium", "A smart notes app: users log in and write notes; the server fills a 'summary' (first two "
                              "sentences) and up to 5 keyword tags extracted from the text for every note; users browse "
                              "by tag and search notes."),
    ("arcade", "hard", "An arcade website with Snake, 2048 and Memory Match playable in the browser, user accounts, "
                       "score submission and a global leaderboard per game."),
    ("reading-list", "easy", "A reading list: users log in, add books with title, author, status (want to read, "
                             "reading, finished) and a 1 to 5 rating, edit them, and filter by status."),
    ("helpdesk", "medium", "A helpdesk: users sign up and log in, open support tickets with subject, description and "
                           "priority, see their own tickets, change a ticket's status (open, in progress, resolved) and "
                           "add comments to it."),
    ("learning", "hard", "A mini learning platform: users create courses with ordered lessons and a multiple-choice "
                         "question per lesson; users enrol in courses, mark lessons complete, answer questions (the "
                         "server grades them) and see their progress percentage per course."),
]
# The website's "High" effort with a lower cost cap so the whole suite fits the budget.
RUN_BUDGET = {"max_tokens": 4_000_000, "max_cost_usd": 0.75, "max_premium_cost_usd": 0.4,
              "max_wall_time_seconds": 3600, "max_retries_per_stage": 3}
TERMINAL = ("done", "failed", "stopped", "cancelled")


def call(method: str, path: str, token: str, body: dict | None = None, key: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    req = urllib.request.Request(API + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def _ts(s: str | None) -> float | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


def _loc(root: Path, patterns: tuple[str, ...]) -> tuple[int, int]:
    files = [p for pat in patterns for p in root.glob(pat) if p.is_file() and "node_modules" not in p.parts]
    return len(files), sum(len(p.read_text(encoding="utf-8", errors="ignore").splitlines()) for p in files)


def _run(cmd: list[str], cwd: Path, timeout: int) -> tuple[bool, str]:
    exe = shutil.which(cmd[0]) or cmd[0]
    try:
        r = subprocess.run([exe, *cmd[1:]], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return r.returncode == 0, (r.stdout + r.stderr)[-300:]
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, str(e)[:300]


def reverify(project: Path) -> dict:
    """Independent of the reviewer: re-run the finished app's backend tests, contract test and frontend build."""
    out: dict = {}
    if (project / "backend").is_dir():
        out["pytest"], _ = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "backend"], project, 300)
        if (project / ".agentforge" / "contract_test.py").is_file():
            out["contract_test"], _ = _run([sys.executable, ".agentforge/contract_test.py"], project, 180)
    fe = project / "frontend"
    if (fe / "node_modules").is_dir():
        out["frontend_build"], _ = _run(["npm", "run", "build"], fe, 300)
    return out


def collect(task: tuple[str, str, str], rid: str) -> dict:
    name, tier, _ = task
    run_dir = ROOT / "data" / "runs" / rid
    d = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    project = run_dir / "project"
    stages = {s["name"]: s for s in d.get("stages", [])}
    review = d.get("review") or {}
    checks = review.get("checks") or []
    req = [c for c in checks if c.get("required", True) and not c.get("skipped")]
    visual = d.get("visual") or {}
    m = re.match(r"(\d+)/(\d+)", str(visual.get("forms") or ""))  # stored as "ok/tried"
    forms_ok, forms_total = (int(m[1]), int(m[2])) if m else (0, 0)
    usage = d.get("usage") or {}
    events = [json.loads(line) for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines() if line]
    escalations = sum(1 for e in events if e.get("type") == "route_decision"
                      and "escalat" in json.dumps(e.get("data", {})).lower())
    contract = project / "contract" / "openapi.yaml"
    endpoints = len(re.findall(r"^\s{4}(get|post|put|patch|delete):", contract.read_text(encoding="utf-8"), re.M)) \
        if contract.is_file() else 0
    be_files, be_loc = _loc(project, ("backend/*.py",))
    fe_files, fe_loc = _loc(project, ("frontend/src/**/*.ts", "frontend/src/**/*.tsx", "frontend/src/**/*.css"))
    start, end = _ts(d.get("created_at")), _ts(d.get("updated_at"))
    return {
        "app": name, "tier": tier, "run_id": rid, "status": d["status"],
        "verified": review.get("verdict") == "approve" and d["status"] == "done",
        "error": (d.get("error") or {}).get("message"),
        "wall_s": round(end - start) if start and end else None,
        "tokens": usage.get("total_tokens", 0), "cost_usd": round(usage.get("estimated_cost_usd") or 0, 4),
        "premium_cost_usd": round(usage.get("premium_cost_usd") or 0, 4),
        "models": [m["model_id"] for m in usage.get("by_model", [])],
        "attempts": {k: stages[k].get("attempt") for k in ("plan_and_contract", "backend_build", "frontend_build",
                                                              "review_and_integrate") if k in stages},
        "first_pass": stages.get("review_and_integrate", {}).get("attempt") == 1 and review.get("verdict") == "approve",
        "required_checks": {"passed": sum(c["passed"] for c in req), "total": len(req)},
        "failed_checks": [c["name"] for c in req if not c["passed"]],
        "visual_rounds": visual.get("round"), "visual_defects": len(visual.get("defects") or []),
        "forms_ok": forms_ok, "forms_total": forms_total,
        "escalations": escalations, "endpoints": endpoints,
        "backend_files": be_files, "backend_loc": be_loc, "frontend_files": fe_files, "frontend_loc": fe_loc,
        "reverify": reverify(project) if d["status"] == "done" else {},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, default=7.0, help="hard cap for the whole suite, USD (router estimates)")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--out", default="bench_system", help="folder under data/ for this suite's records")
    a = ap.parse_args()
    global OUT
    OUT = ROOT / "data" / a.out
    OUT.mkdir(parents=True, exist_ok=True)
    runs_file, results_file = OUT / "runs.json", OUT / "results.json"
    runs: dict = json.loads(runs_file.read_text(encoding="utf-8")) if runs_file.exists() else {}
    token = (ROOT / "data" / "platform_token.txt").read_text(encoding="utf-8").strip()
    by_name = {t[0]: t for t in TASKS}

    if not a.collect:
        # Launch only while finished spend + live spend + the cap of every run in flight stays inside the budget.
        pending = [t for t in TASKS if t[0] not in runs]
        active: dict[str, str] = {n: r["run_id"] for n, r in runs.items() if r.get("status") not in TERMINAL}
        stamp = int(time.time())
        while pending or active:
            spent = sum(r.get("cost_usd", 0) for r in runs.values())
            while pending and len(active) < a.concurrency and spent + RUN_BUDGET["max_cost_usd"] * (len(active) + 1) <= a.budget:
                name, tier, prompt = pending.pop(0)
                try:
                    run = call("POST", "/runs", token, {"prompt": prompt, "project_name": name, "budget": RUN_BUDGET},
                               key=f"bench-sys-{name}-{stamp}")
                except urllib.error.HTTPError as e:
                    print(f"could not start {name}: HTTP {e.code}", flush=True)
                    pending.insert(0, (name, tier, prompt))
                    break
                active[name] = run["id"]
                runs[name] = {"run_id": run["id"], "tier": tier, "status": run["status"], "cost_usd": 0}
                runs_file.write_text(json.dumps(runs, indent=2), encoding="utf-8")
                print(f"{time.strftime('%H:%M:%S')} started {name} ({tier}): {run['id']}", flush=True)
            if pending and not active and spent + RUN_BUDGET["max_cost_usd"] > a.budget:
                print(f"budget guard: ${spent:.2f} spent, not starting {[t[0] for t in pending]}", flush=True)
                break
            time.sleep(15)
            for name, rid in list(active.items()):
                run = call("GET", f"/runs/{rid}", token)
                runs[name].update(status=run["status"], cost_usd=run["usage"]["estimated_cost_usd"] or 0)
                if run["status"] in TERMINAL:
                    active.pop(name)
                    print(f"{time.strftime('%H:%M:%S')} finished {name}: {run['status']} "
                          f"${runs[name]['cost_usd']:.3f}", flush=True)
            runs_file.write_text(json.dumps(runs, indent=2), encoding="utf-8")

    results = []
    for name, r in runs.items():
        if r.get("status") in TERMINAL:
            print(f"collecting {name} ...", flush=True)
            results.append(collect(by_name[name], r["run_id"]))
    results_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
    total = sum(r["cost_usd"] for r in results)
    ok = sum(r["verified"] for r in results)
    print(f"done: {ok}/{len(results)} verified, total ${total:.3f}, results: {results_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
