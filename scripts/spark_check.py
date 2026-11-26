"""Local-mode readiness check: run this the first time the DGX Spark (or any execution machine) is up.

    # on the AgentForge machine, with the SSH tunnel open (docs/LOCAL_MODE.md)
    python scripts/spark_check.py --endpoint http://127.0.0.1:8000 --exec-token-file ~/spark-exec-token --agent
    SPARK_HOST=10.0.0.5 python scripts/spark_check.py --agent           # endpoints :8000 and :8001 on the Spark

Every check sends real requests; nothing is assumed. Exit code 0 only if every required check passed.
A JSON report is written to <AGENTFORGE_LOCAL_ROOT>/spark_check/.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.local.discovery import now_iso, probe_endpoint  # noqa: E402
from engine.local.exec_client import ExecClient, ExecUnavailable  # noqa: E402
from engine.local.probes import probe_model  # noqa: E402
from engine.models import make_adapter  # noqa: E402
from engine.models.types import ModelError  # noqa: E402
from engine.runtime.loop import AgentRuntime, Limits  # noqa: E402
from engine.runtime.session import describe_machine  # noqa: E402
from engine.runtime.tools import Toolbox  # noqa: E402
from engine.storage import StorageRoots  # noqa: E402

AGENT_TASK = ("Create a file mathx.py that defines a function add(a, b) returning a + b, and a file test_mathx.py "
              "with a test that asserts add(2, 3) == 5. Then call finish with status done.")


class Report:
    def __init__(self):
        self.rows: list[dict] = []

    def add(self, name: str, ok: bool | None, detail: str, required: bool = True, **data) -> bool:
        self.rows.append({"check": name, "result": "PASS" if ok else ("SKIP" if ok is None else "FAIL"),
                          "required": required, "detail": detail, **data})
        mark = {True: "PASS", False: "FAIL", None: "SKIP"}[ok]
        print(f"[{mark}] {name}: {detail}", flush=True)
        return bool(ok)

    @property
    def passed(self) -> bool:
        return all(r["result"] != "FAIL" for r in self.rows if r["required"])


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--endpoint", action="append", default=[], help="inference server URL (repeatable)")
    ap.add_argument("--model", help="model id to test (default: first allowed model found)")
    ap.add_argument("--exec-url", default=os.environ.get("AGENTFORGE_EXEC_URL", "http://127.0.0.1:8765"))
    ap.add_argument("--exec-token-file", default=os.environ.get("AGENTFORGE_EXEC_TOKEN_FILE"))
    ap.add_argument("--agent", action="store_true", help="also run a small real agent task with verification")
    ap.add_argument("--timeout", type=float, default=900, help="seconds for model calls (Super is slow)")
    a = ap.parse_args()
    rep = Report()
    print(f"AgentForge local-mode readiness check, {now_iso()}\n")

    # 1. execution service ---------------------------------------------------------------------------------
    client = None
    token_file = Path(a.exec_token_file).expanduser() if a.exec_token_file else None
    machine: dict = {}
    if not token_file or not token_file.is_file():
        rep.add("execution service token", False, "no token file (--exec-token-file / AGENTFORGE_EXEC_TOKEN_FILE); "
                                                  "copy ~/.agentforge-exec/token from the execution machine")
    else:
        client = ExecClient(a.exec_url, token_file.read_text(encoding="utf-8").strip())
        try:
            machine = await client.health()
            rep.add("execution service reachable", True, f"{a.exec_url} -> {machine.get('machine')} "
                                                         f"({machine.get('os')}, {machine.get('arch')})", machine=machine)
            await client.workspaces()  # authenticated call
            rep.add("execution service token accepted", True, "authenticated request succeeded")
            tools = machine.get("tools", {})
            rep.add("python on execution machine", bool(tools.get("python3") or tools.get("python")),
                    describe_machine(machine))
            rep.add("git on execution machine", bool(tools.get("git")), "git found" if tools.get("git") else "git missing")
            rep.add("GPU tools on execution machine", bool(tools.get("nvidia-smi")) or None,
                    "nvidia-smi found" if tools.get("nvidia-smi") else "nvidia-smi not on PATH", required=False)
        except ExecUnavailable as e:
            rep.add("execution service reachable", False, f"{e}. Is the SSH tunnel open? Is the service running "
                                                          "(deploy/spark/exec-service.sh status)?")
            client = None
        except Exception as e:  # noqa: BLE001 - report, don't crash
            rep.add("execution service token accepted", False, f"{type(e).__name__}: {e}")
            client = None

    # 2. inference endpoints ----------------------------------------------------------------------------------
    urls = list(a.endpoint)
    urls += [u.strip() for u in os.environ.get("AGENTFORGE_LOCAL_ENDPOINTS", "").split(",") if u.strip()]
    if os.environ.get("SPARK_HOST"):
        urls += [f"http://{os.environ['SPARK_HOST']}:8000", f"http://{os.environ['SPARK_HOST']}:8001"]
    if not urls:
        urls = ["http://127.0.0.1:8000", "http://127.0.0.1:8001"]  # deploy/spark/serve.sh ports via the tunnel
    found = []
    for u in dict.fromkeys(urls):
        r = await probe_endpoint(u, "check", timeout_s=10)
        if r.status == "up":
            names = ", ".join(f"{m.id} (ctx {m.context_window or 'unknown'}{'' if m.allowed else ', BLOCKED'})"
                              for m in r.models) or "no models"
            rep.add(f"inference server {u}", True, f"{r.kind} {r.version or ''}: {names}", required=False)
            found += [(r, m) for m in r.models if m.allowed]
        else:
            rep.add(f"inference server {u}", None if len(urls) > 1 else False, r.error or r.status, required=False)
    pick = next(((r, m) for r, m in found if not a.model or m.id == a.model or m.id.startswith(a.model)), None)
    if not rep.add("usable local model", pick is not None,
                   f"{pick[1].id} on {pick[0].url}" if pick else "no allowed model answered on any endpoint"):
        return finish(rep)
    r, info = pick

    # 3. real model calls ----------------------------------------------------------------------------------
    adapter = make_adapter(r.kind, r.url, info.id, info=info, timeout_s=a.timeout)
    t0 = time.monotonic()
    try:
        res = await adapter.chat([{"role": "user", "content": "Reply with the single word: ready"}], max_tokens=256,
                                 temperature=0)
        rep.add("chat completion", bool(res.text.strip() or res.reasoning),
                f"{time.monotonic() - t0:.1f}s, {res.usage.output_tokens} tokens, reply {res.text.strip()[:60]!r}")
    except ModelError as e:
        rep.add("chat completion", False, str(e))
        return finish(rep)
    probes = await probe_model(info, adapter)
    for k, p in probes.items():
        ok = True if p["outcome"] == "yes" else (None if k != "tool_calling" else False)
        rep.add(f"probe {k}", ok, f"{p['outcome']}: {p['detail']}", required=False)
    if probes["tool_calling"]["outcome"] != "yes":
        rep.add("tool calling usable", "prompted fallback works" in probes["tool_calling"]["detail"] or None,
                "native tool calls missing; the runtime will use prompted tool calls", required=False)

    # 4. agent smoke test --------------------------------------------------------------------------------------
    if a.agent:
        if not client:
            rep.add("agent task", False, "skipped: execution service not available")
        else:
            ws = f"spark-check-{int(time.time())}"
            await client.create_workspace(ws)
            py = "python3" if machine.get("tools", {}).get("python3") else "python"
            verify = f'{py} -c "from mathx import add; assert add(2, 3) == 5; print(\'verified\')"'
            events: list[tuple[str, dict]] = []
            rt = AgentRuntime(make_adapter(r.kind, r.url, info.id, info=info, timeout_s=a.timeout),
                              Toolbox(client, ws), lambda t, d: events.append((t, d)),
                              Limits(max_iterations=20, verify_command=verify, wall_timeout_s=3600),
                              environment=describe_machine(machine))
            out = await rt.run(AGENT_TASK)
            tools_used = [d["name"] for t, d in events if t == "tool_call"]
            rep.add("agent task (create files, verified)", out.status == "completed",
                    f"status {out.status} after {out.iterations} steps; tools {tools_used}; {out.summary[:200]}",
                    outcome=out.to_dict())
    return finish(rep)


def finish(rep: Report) -> int:
    roots = StorageRoots.from_env()
    d = roots.local / "spark_check"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{now_iso().replace(':', '')}.json"
    f.write_text(json.dumps({"at": now_iso(), "passed": rep.passed, "checks": rep.rows}, indent=1, default=str),
                 encoding="utf-8")
    print(f"\n{'READY' if rep.passed else 'NOT READY'}: report {f}")
    return 0 if rep.passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
