"""Single-shot baseline: each rival model writes the whole app in ONE reply, then the same deterministic checks
AgentForge's own builds face decide pass or fail. Same 15 requests as scripts/bench_system.py, same stack, same API
conventions as AgentForge's Planner is given, same frontend toolchain.

    .venv/Scripts/python scripts/bench_oneshot.py --budget 10              # all models x all apps (resumable)
    .venv/Scripts/python scripts/bench_oneshot.py --models openai/gpt-oss-120b --apps todo --budget 1   # pilot

Scoring (no model judges anything):
  backend  = AgentForge's run_backend_checks on the model's own contract: required files, compiles, lint, pytest,
             contract test (every endpoint called with sample data; status codes and response fields compared)
  frontend = files present, npm install, tsc --noEmit (strict), vite build, no placeholders, calls the /api backend
  verified = every check above passes. AgentForge's apps additionally passed a typed-client and integration check.
Results: data/bench_oneshot/results.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from dotenv import load_dotenv  # noqa: E402
from openai import OpenAI  # noqa: E402

from bench_system import TASKS  # noqa: E402
from engine.agents.backend_checks import run_backend_checks  # noqa: E402
from engine.agents.contract import load_contract  # noqa: E402
from engine.agents.frontend_checks import PLACEHOLDERS  # noqa: E402
from engine.agents.runner import LocalRunner  # noqa: E402

OUT = ROOT / "data" / "bench_oneshot"
TEMPLATE = ROOT / "engine" / "agents" / "templates" / "frontend"
BASE_URL = "https://api.tokenfactory.nebius.com/v1"
# id -> (label, maker, $ per 1M input, $ per 1M output); prices from /v1/models?verbose=true on 2026-11-02
MODELS = {
    "openai/gpt-oss-120b": ("gpt-oss-120b", "OpenAI", 0.15, 0.60),
    "google/gemma-3-27b-it": ("Gemma 3 27B", "Google", 0.10, 0.30),
    "nvidia/nemotron-3-super-120b-a12b": ("Nemotron 3 Super", "NVIDIA", 0.30, 0.90),
    "deepseek-ai/DeepSeek-V4-Pro": ("DeepSeek V4 Pro", "DeepSeek", 1.75, 3.50),
    "Qwen/Qwen3.5-397B-A17B": ("Qwen 3.5 397B", "Alibaba", 0.60, 3.60),
    "moonshotai/Kimi-K2.7-Code": ("Kimi K2.7 Code", "Moonshot", 0.95, 4.00),
}
MAX_OUT = {"google/gemma-3-27b-it": 32000}  # its 110k context leaves room for ~32k of output
DEFAULT_MAX_OUT = 48000

SYSTEM = """You are an expert full-stack engineer. Build the COMPLETE, working application in ONE reply.

Output every file in exactly this format, and nothing else:
<<<FILE relative/path>>>
file content
<<<END>>>

Files you must write:
- contract/openapi.yaml - the application's API as OpenAPI 3.1 YAML.
- backend/app.py - a FastAPI application object named `app`. Store data in SQLite with the stdlib sqlite3 module at
  the path os.environ.get("AF_DB", "app.db"); create tables at import time.
- backend/test_app.py - pytest tests using fastapi.testclient.TestClient(app) covering every endpoint.
- frontend/src/main.tsx (renders <App/> into #root) and frontend/src/App.tsx, plus any other files under frontend/src/.

Python packages available: fastapi, pydantic v2, httpx, pytest, PyYAML and the standard library. Nothing else.
Already provided, do not write them: frontend/package.json (react 19, react-dom 19, vite 7, typescript 5.9,
@vitejs/plugin-react; no other npm packages), frontend/index.html (loads /src/main.tsx), frontend/vite.config.ts
(proxies /api to the backend) and frontend/tsconfig.json (strict). Call the backend with fetch on relative /api URLs.

API contract rules:
- "openapi": "3.1.0", an info block with title and version, every path under /api/.
- Every POST/PUT/PATCH that takes input has requestBody -> content -> application/json -> schema with "required"
  fields. Every operation has a 200 or 201 response with an application/json schema; arrays use type array + items.
- Use components.schemas with $ref for shared objects. Response objects have named properties.
- If users must log in: POST /api/register and POST /api/login returning {token, username}; protect endpoints with
  "security": [{"bearer": []}] and define components.securitySchemes.bearer (type http, scheme bearer).
- The backend must implement the contract exactly.

Your app is graded automatically: pytest must pass; a contract test calls every endpoint in your contract with
sample data (register/login first for a token) and checks status codes and response fields; `tsc --noEmit` and
`vite build` must succeed; no TODOs, placeholder links, lorem ipsum, alert() or empty handlers."""

# A file ends at <<<END>>>, at the next <<<FILE>>> or at the end of the reply (the last END is often left off)
# "FILE" is optional: some models drop the word and write <<<path>>>, which is still unambiguous
FILE_RE = re.compile(r"<<<(?!END>)(?:FILE\s+)?([^>\n]+?)\s*>>>\n(.*?)(?:\n?<<<END>>>+|(?=\n<<<(?!END>))|\Z)", re.S)
ALLOWED = ("contract/", "backend/", "frontend/src/")
SPEND_LOCK, FE_LOCK = threading.Lock(), threading.Lock()


def generate(client: OpenAI, model: str, prompt: str) -> tuple[str, dict]:
    """Streamed, so a long generation keeps its connection alive (a 15-minute non-streamed call was dropped)."""
    t0 = time.time()
    stream = client.chat.completions.create(model=model, max_tokens=MAX_OUT.get(model, DEFAULT_MAX_OUT), temperature=0.2,
                                            messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                                            stream=True, stream_options={"include_usage": True}, timeout=1800)
    parts, usage, finish = [], None, None
    for ch in stream:
        if ch.usage:
            usage = ch.usage
        if ch.choices:
            parts.append(ch.choices[0].delta.content or "")
            finish = ch.choices[0].finish_reason or finish
    text = "".join(parts)
    # no usage chunk (some providers) -> estimate at 4 characters a token so the budget guard still counts it
    inp, out = (usage.prompt_tokens, usage.completion_tokens) if usage else (len(SYSTEM + prompt) // 4, len(text) // 4)
    _, _, pin, pout = MODELS[model]
    return text, {"input_tokens": inp, "output_tokens": out, "cost_usd": round((inp * pin + out * pout) / 1e6, 6),
                  "gen_s": round(time.time() - t0, 1), "finish_reason": finish}


def write_project(text: str, project: Path, app_name: str) -> list[str]:
    if project.exists():
        shutil.rmtree(project, ignore_errors=True)
    files = []
    for path, body in FILE_RE.findall(re.sub(r"<think>.*?</think>", "", text, flags=re.S)):
        path = path.strip().strip("`").replace("\\", "/").lstrip("./")
        if ".." in path.split("/") or not path.startswith(ALLOWED):
            continue
        body = re.sub(r"^```[\w-]*\n|\n```\s*$", "", body)
        (project / path).parent.mkdir(parents=True, exist_ok=True)
        (project / path).write_text(body + "\n", encoding="utf-8")
        files.append(path)
    fe = project / "frontend"
    fe.mkdir(parents=True, exist_ok=True)
    for name in ("package.json", "tsconfig.json", "vite.config.ts"):
        shutil.copy(TEMPLATE / f"{name}.tmpl", fe / name)
    (fe / "index.html").write_text((TEMPLATE / "index.html.tmpl").read_text(encoding="utf-8").replace("{title}", app_name),
                                   encoding="utf-8")
    return files


def _run(cmd: list[str], cwd: Path, timeout: int) -> tuple[bool, str]:
    exe = shutil.which(cmd[0]) or cmd[0]
    try:
        r = subprocess.run([exe, *cmd[1:]], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return r.returncode == 0, (r.stdout + r.stderr)[-1500:]
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, str(e)[:500]


def scaffold_modules() -> Path:
    """One npm install of the fixed template, shared by every project through a directory junction."""
    s = OUT / "_scaffold"
    if not (s / "node_modules" / "vite").is_dir():
        s.mkdir(parents=True, exist_ok=True)
        shutil.copy(TEMPLATE / "package.json.tmpl", s / "package.json")
        ok, log = _run(["npm", "install", "--no-audit", "--no-fund", "--loglevel=error"], s, 600)
        if not ok:
            raise SystemExit(f"scaffold npm install failed: {log}")
    return s / "node_modules"


def frontend_checks(project: Path, modules: Path) -> list[dict]:
    fe, out = project / "frontend", []
    add = lambda name, ok, log="": out.append({"name": name, "passed": bool(ok), "log": log[-800:]})  # noqa: E731
    missing = [f for f in ("src/main.tsx", "src/App.tsx") if not (fe / f).is_file()]
    add("frontend files", not missing, f"missing {missing}" if missing else "")
    if missing:
        return out
    src = {str(p.relative_to(fe)): p.read_text(encoding="utf-8", errors="ignore") for p in (fe / "src").rglob("*")
           if p.is_file() and p.suffix in (".ts", ".tsx")}
    ph = [f"{p}: {what}" for p, t in src.items() for rx, what in PLACEHOLDERS if rx.search(t)]
    add("no placeholders", not ph, "\n".join(ph[:10]))
    add("calls the backend", any("/api" in t for t in src.values()), "no /api call found in frontend/src")
    if not (fe / "node_modules").exists():
        subprocess.run(["cmd", "/c", "mklink", "/J", str(fe / "node_modules"), str(modules)], capture_output=True)
    with FE_LOCK:  # vite and tsc share the junctioned node_modules (and its .vite cache)
        ok, log = _run(["node", "node_modules/typescript/bin/tsc", "--noEmit", "-p", "tsconfig.json"], fe, 240)
        add("typecheck (tsc)", ok, log)
        ok, log = _run(["node", "node_modules/vite/bin/vite.js", "build", "--logLevel", "warn"], fe, 300)
        add("build (vite)", ok and (fe / "dist" / "index.html").is_file(), log)
    return out


def backend_checks(project: Path) -> tuple[list[dict], int]:
    spec = project / "contract" / "openapi.yaml"
    try:
        contract = load_contract(spec)
    except Exception as e:  # noqa: BLE001 - any parse/shape failure means there is no usable contract
        return [{"name": "contract valid", "passed": False, "log": str(e)[:800]}], 0
    res = [{"name": "contract valid", "passed": True, "log": f"{len(contract.endpoints)} endpoints"}]
    res += [{"name": c.name, "passed": c.passed and not c.skipped, "log": (c.log or "")[-800:]}
            for c in run_backend_checks(project, contract, LocalRunner())]
    return res, len(contract.endpoints)


def loc(project: Path) -> int:
    return sum(len(p.read_text(encoding="utf-8", errors="ignore").splitlines()) for p in project.rglob("*")
               if p.is_file() and p.suffix in (".py", ".ts", ".tsx", ".css") and "node_modules" not in p.parts
               and "dist" not in p.parts and ".agentforge" not in p.parts)


def one(client: OpenAI, model: str, task: tuple[str, str, str], modules: Path, state: dict, budget: float,
        rescore: dict | None = None) -> dict | None:
    """Generate and score one app; with `rescore` (an earlier record), re-score its saved reply without calling the model."""
    app, tier, prompt = task
    project = OUT / "projects" / MODELS[model][0].replace(" ", "-").lower() / app
    if rescore:
        t0 = time.time()
        text = (project / "_reply.txt").read_text(encoding="utf-8")
        usage = {k: rescore[k] for k in ("input_tokens", "output_tokens", "cost_usd", "gen_s", "finish_reason")}
        return score(model, app, tier, project, text, usage, modules, state, t0 - rescore["gen_s"])
    with SPEND_LOCK:
        spent = sum(r["cost_usd"] for r in state["results"])
        if spent + 0.25 > budget:  # 0.25 = worst single call seen in the pilot, with margin
            print(f"budget guard: ${spent:.2f} spent, skipping {model} {app}", flush=True)
            return None
    t0 = time.time()
    try:
        text, usage = generate(client, model, prompt)
    except Exception as e:  # noqa: BLE001 - a provider error is a failed attempt, recorded as such
        text, usage = "", {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "gen_s": round(time.time() - t0, 1),
                           "finish_reason": f"error: {str(e)[:200]}"}
    return score(model, app, tier, project, text, usage, modules, state, t0)


def score(model: str, app: str, tier: str, project: Path, text: str, usage: dict, modules: Path, state: dict,
          t0: float) -> dict:
    files = write_project(text, project, app)
    (project / "_reply.txt").write_text(text, encoding="utf-8")
    be, endpoints = backend_checks(project) if files else ([{"name": "files written", "passed": False, "log": "no files parsed"}], 0)
    fe = frontend_checks(project, modules) if files else []
    checks = be + fe
    r = {"model": model, "label": MODELS[model][0], "maker": MODELS[model][1], "app": app, "tier": tier, **usage,
         "files": len(files), "endpoints": endpoints, "loc": loc(project) if files else 0,
         "checks": [{k: c[k] for k in ("name", "passed")} for c in checks],
         "failed": [c["name"] for c in checks if not c["passed"]],
         "first_failure_log": next((c["log"] for c in checks if not c["passed"]), ""),
         "verified": bool(files) and all(c["passed"] for c in checks), "wall_s": round(time.time() - t0, 1)}
    with SPEND_LOCK:
        state["results"] = [x for x in state["results"] if not (x["model"] == model and x["app"] == app)] + [r]
        (OUT / "results.json").write_text(json.dumps(state["results"], indent=1), encoding="utf-8")
    print(f"{time.strftime('%H:%M:%S')} {MODELS[model][0]:<17} {app:<15} {'VERIFIED' if r['verified'] else 'failed: ' + ', '.join(r['failed'][:3])}"
          f"  ${r['cost_usd']:.3f}  {r['output_tokens']} out tok  {r['finish_reason']}", flush=True)
    return r


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, default=10.0)
    ap.add_argument("--models", nargs="*", default=list(MODELS))
    ap.add_argument("--apps", nargs="*", default=[t[0] for t in TASKS])
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--rescore", action="store_true", help="re-parse saved replies that yielded fewer than 5 files (no model calls)")
    a = ap.parse_args()
    load_dotenv(ROOT / ".env")
    OUT.mkdir(parents=True, exist_ok=True)
    rf = OUT / "results.json"
    state = {"results": json.loads(rf.read_text(encoding="utf-8")) if rf.exists() else []}
    done = {(r["model"], r["app"]) for r in state["results"]}
    client = OpenAI(base_url=BASE_URL, api_key=os.environ["NEBIUS_API_KEY"], max_retries=2)
    modules = scaffold_modules()
    # app-major order: every model gets the same apps first, so a budget stop leaves a fair comparison
    if a.rescore:
        old = {(r["model"], r["app"]): r for r in state["results"] if r["files"] < 5 and r["output_tokens"]}
        jobs = [(m, t, old[(m, t[0])]) for t in TASKS for m in a.models if (m, t[0]) in old]
    else:
        jobs = [(m, t, None) for t in TASKS if t[0] in a.apps for m in a.models if (m, t[0]) not in done]
    with ThreadPoolExecutor(a.workers) as pool:
        list(pool.map(lambda j: one(client, j[0], j[1], modules, state, a.budget, j[2]), jobs))
    total = sum(r["cost_usd"] for r in state["results"])
    for m in a.models:
        rs = [r for r in state["results"] if r["model"] == m]
        print(f"{MODELS[m][0]:<17} {sum(r['verified'] for r in rs)}/{len(rs)} verified  ${sum(r['cost_usd'] for r in rs):.3f}")
    print(f"total ${total:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
