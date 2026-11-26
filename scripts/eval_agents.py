"""Repeatable Frontend/Backend agent evaluation: same contracts, different prompt versions (or routing), same scoring.

    .venv/Scripts/python scripts/eval_agents.py --versions v1 v2 --apps all --budget 3        # SPENDS MODEL BUDGET
    .venv/Scripts/python scripts/eval_agents.py --report data/eval_agents/<stamp>             # re-render a report

Inputs: the fixed benchmark apps in data/bench_apps/fixtures.json (contract, plan and prompt of a finished run). For
every (version, app) the Backend and Frontend agents build from an empty workspace against the SAME contract, in
parallel, exactly as the pipeline does (no planner variance). Nothing below is judged by a model:

  correctness   the deterministic Reviewer's required checks (contract tests, pytest, tsc, vite build, served together)
  tests         number of backend test functions and whether they pass
  security      Security agent findings by severity (static + secrets + deps + safe loopback probes)
  quality       ruff findings in backend/, TypeScript files and lines in frontend/src
  visual        (--visual) Playwright at 1440px and 390px: measured layout/console/form defects
  integration   the "served with backend" frontend check
  cost / time   router estimates and wall time per build
Results: data/eval_agents/<stamp>/results.json and REPORT.md (a comparison table per metric and version).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.agents.backend import BackendAgent
from engine.agents.contract import load_contract
from engine.agents.frontend import FrontendAgent
from engine.agents.runner import default_runner
from engine.reviewer import agentforge as reviewer_af
from engine.router import AccountLedger, ModelRouter, RouterConfig, RouterStopped
from engine.router.config import load_dotenv
from engine.schemas import TaskAssignment
from engine.security import SecurityAgent

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "eval_agents"
COPY = ("contract", "plan.json", "task_assignments.json", "types.ts")


def tasks_text(plan: dict, owner: str) -> str:
    lines = []
    for t in plan.get("tasks", []):
        if t.get("owner") != owner:
            continue
        lines.append(f"- {t['task_id']} {t['title']}: {t['description']}")
        if t.get("endpoints"):
            lines.append(f"  endpoints: {', '.join(t['endpoints'])}")
        lines.append("  acceptance: " + "; ".join(t.get("acceptance_checks", [])))
    return "\n".join(lines)


def prepare(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    for name in COPY:
        p = src / name
        if p.is_dir():
            shutil.copytree(p, dst / name)
        elif p.is_file():
            shutil.copy2(p, dst / name)


def count_tests(root: Path) -> int:
    return sum(len(re.findall(r"^\s*(?:async\s+)?def test_", p.read_text(encoding="utf-8", errors="replace"), re.MULTILINE))
               for p in (root / "backend").rglob("test_*.py"))


def ruff_count(root: Path) -> int | None:
    try:
        r = subprocess.run([sys.executable, "-m", "ruff", "check", "--output-format", "json", "backend"], cwd=root,
                           capture_output=True, text=True, timeout=120)
        return len(json.loads(r.stdout or "[]"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def fe_size(root: Path) -> dict:
    files = [p for p in (root / "frontend" / "src").rglob("*.ts*") if "generated" not in p.name]
    return {"files": len(files), "lines": sum(len(p.read_text(encoding="utf-8", errors="replace").splitlines())
                                               for p in files)}


async def build_one(version: str, app: str, src: Path, prompt: str, base: ModelRouter, out: Path, visual: bool) -> dict:
    ws = out / version.replace("=", "-").replace(",", "_") / app / "project"
    prepare(src, ws)
    plan = json.loads((ws / "plan.json").read_text(encoding="utf-8")) if (ws / "plan.json").exists() else {}
    contract = load_contract(ws / "contract" / "openapi.yaml")
    router = base.for_run(f"eval-{version}-{app}")
    runner = default_runner()
    tm = SecurityAgent().assess(prompt, contract)

    def instr(owner: str) -> str:
        t = f"Implement the {owner} for: {prompt}"
        brief = tasks_text(plan, owner)
        t = f"{t}\n\nPlanner tasks for the {owner} (from plan.json):\n{brief}" if brief else t
        return t + "\n\nSecurity requirements (Security agent threat model; a scanner checks them after the build):\n" \
            + tm.brief()

    t0 = time.monotonic()
    row: dict = {"version": version, "app": app}
    try:
        be, fe = await asyncio.gather(
            BackendAgent(router, runner).run(TaskAssignment(stage_id=f"{app}-be", agent="backend",
                                                            contract_ref="contract/openapi.yaml",
                                                            instructions=instr("backend")), ws),
            FrontendAgent(router, runner).run(TaskAssignment(stage_id=f"{app}-fe", agent="frontend",
                                                             contract_ref="contract/openapi.yaml",
                                                             files_allowed=["frontend/**"],
                                                             instructions=instr("frontend")), ws))
        row["backend_ok"], row["frontend_ok"] = be.ok, fe.ok
    except RouterStopped as e:
        row["error"] = f"router stopped: {e.reason}"
    row["build_s"] = round(time.monotonic() - t0, 1)
    rep = await asyncio.to_thread(reviewer_af.review, ws, contract, runner, f"{app}-review", 1, True, None)
    req = [c for c in rep["checks"] if c["required"]]
    row["verified"] = rep["verdict"] == "approve"
    row["required_passed"] = f"{sum(c['passed'] for c in req)}/{len(req)}"
    row["integration"] = next((c["passed"] for c in rep["checks"] if "served with backend" in c["name"]), None)
    row["failed_checks"] = [c["name"] for c in req if not c["passed"]]
    row["tests"] = count_tests(ws)
    row["ruff"] = ruff_count(ws)
    row["frontend_size"] = fe_size(ws)
    sec = await asyncio.to_thread(SecurityAgent().scan, ws, network_authorized=False)
    row["security"] = sec.counts()
    row["security_open_rules"] = sorted({f.rule_id for f in sec.findings if f.verification_status == "open"
                                         and f.severity.rank <= 2})
    if visual and row["verified"]:
        try:
            from engine.agents.visual import inspect_workspace
            vr = await asyncio.to_thread(inspect_workspace, ws, ws / ".agentforge" / "visual" / "eval")
            row["visual_defects"] = len(vr.defects())
            row["forms"] = f"{vr.forms_ok}/{vr.forms_tried}"
        except Exception as e:  # noqa: BLE001
            row["visual_error"] = str(e)[:200]
    u = router.usage_summary()
    row["cost_usd"], row["tokens"] = u["estimated_cost_usd"], u["total_tokens"]
    return row


def summarize(rows: list[dict]) -> dict:
    out: dict = {}
    for v in sorted({r["version"] for r in rows}):
        rs = [r for r in rows if r["version"] == v]
        n = len(rs)

        def avg(key, rs=rs):
            xs = [r[key] for r in rs if isinstance(r.get(key), (int, float))]
            return round(sum(xs) / len(xs), 3) if xs else None
        out[v] = {"apps": n, "verified": sum(bool(r.get("verified")) for r in rs),
                  "integration_ok": sum(bool(r.get("integration")) for r in rs),
                  "avg_tests": avg("tests"), "avg_ruff": avg("ruff"), "avg_cost_usd": avg("cost_usd"),
                  "avg_build_s": avg("build_s"), "avg_visual_defects": avg("visual_defects"),
                  "security_high_plus": sum(r.get("security", {}).get("critical", 0) + r.get("security", {}).get("high", 0)
                                            for r in rs),
                  "security_medium": sum(r.get("security", {}).get("medium", 0) for r in rs),
                  "total_cost_usd": round(sum(r.get("cost_usd") or 0 for r in rs), 4)}
    return out


def markdown(res: dict) -> str:
    s = res["summary"]
    vs = list(s)
    keys = ["apps", "verified", "integration_ok", "avg_tests", "avg_ruff", "security_high_plus", "security_medium",
            "avg_visual_defects", "avg_build_s", "avg_cost_usd", "total_cost_usd"]
    lines = [f"# Agent evaluation {res['stamp']}", "", f"Profile: `{res['profile']}`. Apps: {', '.join(res['apps'])}.", "",
             "| Metric | " + " | ".join(vs) + " |", "|---|" + "---|" * len(vs)]
    lines += [f"| {k} | " + " | ".join(str(s[v].get(k)) for v in vs) + " |" for k in keys]
    lines += ["", "## Per app", "", "| Version | App | Verified | Required | Tests | Ruff | Sec C/H/M | Cost | Time |",
              "|---|---|---|---|---|---|---|---|---|"]
    for r in res["rows"]:
        sc = r.get("security", {})
        lines.append(f"| {r['version']} | {r['app']} | {'yes' if r.get('verified') else 'no'} | {r.get('required_passed')} | "
                     f"{r.get('tests')} | {r.get('ruff')} | {sc.get('critical', 0)}/{sc.get('high', 0)}/{sc.get('medium', 0)} | "
                     f"${r.get('cost_usd', 0):.3f} | {r.get('build_s')}s |")
    return "\n".join(lines) + "\n"


async def main_async(a) -> int:
    load_dotenv()
    fixtures = json.loads(Path(a.fixtures).read_text(encoding="utf-8"))
    apps = list(fixtures) if a.apps == ["all"] else a.apps
    cfg = RouterConfig.load()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = OUT / stamp
    out.mkdir(parents=True, exist_ok=True)
    base = ModelRouter(cfg, account=AccountLedger(cfg, out / "ledger.json"))
    rows: list[dict] = []
    spent = 0.0
    for v in a.versions:
        # versions run one after another (the env vars are process-wide). "v2" = every role; a combo such as
        # "backend=v2,frontend=v1" pins roles individually.
        for k in [k for k in os.environ if k.startswith("AF_PROMPT_VERSION")]:
            del os.environ[k]
        if "=" in v:
            for part in v.split(","):
                role, ver = part.split("=", 1)
                os.environ[f"AF_PROMPT_VERSION_{role.strip().upper()}"] = ver.strip()
        else:
            os.environ["AF_PROMPT_VERSION"] = v
        for i in range(0, len(apps), a.parallel):
            if spent >= a.budget:
                print(f"budget reached (${spent:.3f} >= ${a.budget}); stopping", flush=True)
                break
            batch = apps[i:i + a.parallel]
            jobs = []
            for app in batch:
                fx = fixtures[app]
                src = Path(fx["project"])
                run_json = src.parent / "run.json"
                prompt = json.loads(run_json.read_text(encoding="utf-8"))["prompt"] if run_json.exists() else app
                jobs.append(build_one(v, app, src, prompt, base, out, a.visual))
            for r in await asyncio.gather(*jobs, return_exceptions=True):
                if isinstance(r, BaseException):
                    r = {"version": v, "app": "?", "error": f"{type(r).__name__}: {r}"[:300]}
                rows.append(r)
                spent += r.get("cost_usd") or 0
                print(json.dumps({k: r.get(k) for k in ("version", "app", "verified", "required_passed", "cost_usd")}),
                      flush=True)
    res = {"stamp": stamp, "profile": os.environ.get("AF_ROUTER_CONFIG", "config/models.toml"), "apps": apps,
           "versions": a.versions, "rows": rows, "summary": summarize(rows), "spent_usd": round(spent, 4)}
    (out / "results.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    (out / "REPORT.md").write_text(markdown(res), encoding="utf-8")
    print(f"report: {out / 'REPORT.md'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", default=str(ROOT / "data" / "bench_apps" / "fixtures.json"))
    ap.add_argument("--apps", nargs="+", default=["all"])
    ap.add_argument("--versions", nargs="+", default=["v1", "v2"])
    ap.add_argument("--budget", type=float, default=3.0, help="stop launching new builds once the estimate reaches it")
    ap.add_argument("--parallel", type=int, default=2)
    ap.add_argument("--visual", action="store_true")
    ap.add_argument("--report", help="re-render REPORT.md from an existing results folder")
    a = ap.parse_args()
    if a.report:
        res = json.loads((Path(a.report) / "results.json").read_text(encoding="utf-8"))
        (Path(a.report) / "REPORT.md").write_text(markdown(res), encoding="utf-8")
        return 0
    return asyncio.run(main_async(a))


if __name__ == "__main__":
    raise SystemExit(main())
