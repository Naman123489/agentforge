"""Agent runtime mechanics.

The MODEL is scripted here (ScriptedAdapter replays fixed replies) so each control-flow path is tested
deterministically. Everything else is real: the execution service runs in-process over ASGI, files are written to
a temp workspace and commands are real subprocesses. Live-model runs are in test_live_local.py.
"""

from __future__ import annotations

import asyncio
import json
import sys

import httpx
import pytest

from engine.local.exec_client import ExecClient
from engine.models.types import ChatResult, ModelError, ToolCall, Usage
from engine.router.health import ErrorKind
from engine.runtime.loop import AgentRuntime, Limits
from engine.runtime.tools import Toolbox
from exec_service.app import create_app
from exec_service.support import ExecConfig

PY = "\"" + sys.executable.replace("\\", "/") + "\""
TOKEN = "k" * 43


class ScriptedAdapter:
    """Replays replies in order. Each item is a ChatResult, a ModelError to raise, or a callable(messages)."""

    def __init__(self, script, context_window=8192):
        self.script = list(script)
        self.model = "scripted"
        self.context_window = context_window
        self.calls: list[list[dict]] = []
        self.kwargs: list[dict] = []

    async def chat(self, messages, **kw):
        self.calls.append(messages)
        self.kwargs.append(kw)
        if not self.script:
            return ChatResult(text="(script exhausted)")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(messages)
        return item

    def describe(self):
        return {"tool_mode": "native"}


def say(text):
    return ChatResult(text=text, usage=Usage(10, 5))


def call(name, **args):
    return ChatResult(text="", tool_calls=[ToolCall(f"c_{name}_{len(json.dumps(args))}", name, args)], usage=Usage(10, 5),
                      tool_mode="native")


@pytest.fixture()
def env(tmp_path):
    cfg = ExecConfig(workspace_root=tmp_path / "ws", state_dir=tmp_path / "state", default_timeout_s=60)
    app = create_app(cfg, token=TOKEN)
    client = ExecClient("http://exec", TOKEN, transport=httpx.ASGITransport(app=app))
    (cfg.workspace_root / "proj").mkdir(parents=True)
    (cfg.workspace_root / "proj" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    return client, cfg


def runtime(client, script, **limits):
    events: list[tuple[str, dict]] = []
    rt = AgentRuntime(ScriptedAdapter(script), Toolbox(client, "proj"), lambda t, d: events.append((t, d)),
                      Limits(**{"model_retries": 2, **limits}))
    return rt, events


VERIFY = f'{PY} -c "import calc; assert calc.add(2, 3) == 5"'


def test_completed_only_after_real_verification(env):
    client, cfg = env
    rt, events = runtime(client, [
        say("1. read calc.py 2. fix add 3. verify"),
        call("read_file", path="calc.py"),
        call("edit_file", path="calc.py", old="a - b", new="a + b"),
        call("finish", status="done", summary="fixed add", verify_command=VERIFY),
    ])
    out = asyncio.run(rt.run("fix add"))
    assert out.status == "completed", out
    assert out.verification["passed"] is True and out.verification["exit_code"] == 0
    assert "a + b" in (cfg.workspace_root / "proj" / "calc.py").read_text()
    types = [t for t, _ in events]
    assert types.index("plan") < types.index("tool_call") < types.index("verification_finished") < types.index("finished")
    # the model saw the real file content
    assert any("return a - b" in str(m.get("content")) for m in rt.adapter.calls[2])


def test_claimed_done_but_verification_fails_is_not_completed(env):
    client, _ = env
    rt, events = runtime(client, [
        say("plan"),
        call("finish", status="done", summary="all good", verify_command=VERIFY),  # nothing was fixed
        call("finish", status="failed", summary="could not fix"),
    ])
    out = asyncio.run(rt.run("fix add"))
    assert out.status == "failed"
    assert ("recovery", {"reason": "verification_failed", "command": VERIFY}) in events


def test_unverified_done_is_reported_as_unverified(env):
    client, _ = env
    rt, _ = runtime(client, [say("plan"), call("finish", status="done", summary="did it")])
    assert asyncio.run(rt.run("x")).status == "done_unverified"


def test_recovers_from_failed_tool(env):
    client, cfg = env
    rt, events = runtime(client, [
        say("plan"),
        call("edit_file", path="calc.py", old="a ~ b", new="a + b"),        # no match -> error observation
        call("read_file", path="calc.py"),
        call("edit_file", path="calc.py", old="a - b", new="a + b"),
        call("finish", status="done", summary="fixed", verify_command=VERIFY),
    ])
    out = asyncio.run(rt.run("fix add"))
    assert out.status == "completed"
    errs = [d for t, d in events if t == "tool_result" and not d["ok"]]
    assert errs and errs[0]["error"] == "edit_no_match"
    # the error was fed back to the model
    assert any("ERROR (edit_no_match)" in str(m.get("content")) for m in rt.adapter.calls[2])


def test_bad_arguments_get_schema_hint(env):
    client, _ = env
    rt, events = runtime(client, [say("p"), call("edit_file", path="calc.py", content="x"),
                                  call("finish", status="failed", summary="gave up")])
    asyncio.run(rt.run("x"))
    res = [d for t, d in events if t == "tool_result"][0]
    assert res["error"] == "bad_arguments" and "Expected arguments for edit_file" in res["output"]


def test_repeated_failure_triggers_change_of_approach(env):
    client, _ = env
    bad = call("run_command", command=f'{PY} -c "import sys; sys.exit(2)"')
    rt, events = runtime(client, [say("p"), bad, bad, bad, call("finish", status="failed", summary="no")])
    asyncio.run(rt.run("x"))
    assert any(t == "recovery" and d["reason"] == "repeated_failure" for t, d in events)


def test_real_command_output_reaches_model(env):
    client, _ = env
    rt, events = runtime(client, [say("p"), call("run_command", command=f'{PY} -c "print(6*7)"'),
                                  call("finish", status="done", summary="printed")])
    asyncio.run(rt.run("x"))
    res = [d for t, d in events if t == "tool_result"][0]
    assert res["ok"] and res["data"]["exit_code"] == 0 and "42" in res["data"]["stdout"]


def test_cancel_kills_running_command(env):
    client, cfg = env

    async def go():
        rt, events = runtime(client, [say("p"), call("run_command", command=f'{PY} -c "import time; time.sleep(60)"')])
        task = asyncio.create_task(rt.run("x"))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if (await client.request("GET", "/v1/exec/running"))["running"]:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.5)
        return events, (await client.request("GET", "/v1/exec/running"))["running"]

    events, running = asyncio.run(go())
    assert running == []
    assert [d for t, d in events if t == "finished"][0]["status"] == "cancelled"


def test_destructive_command_waits_for_approval_and_respects_denial(env):
    client, cfg = env
    (cfg.workspace_root / "proj" / "junk").mkdir()
    seen = []

    async def deny(appr):
        seen.append(appr)
        return "denied"

    rt, events = runtime(client, [say("p"), call("run_command", command="git reset --hard"),
                                  call("finish", status="blocked", summary="needs approval")])
    rt.approval_waiter = deny
    out = asyncio.run(rt.run("x"))
    assert out.status == "blocked"
    assert seen and "discards uncommitted work" in seen[0]["reasons"]
    assert any(t == "approval_required" for t, _ in events)
    res = [d for t, d in events if t == "tool_result"][0]
    assert res["error"] == "approval_denied"


def test_approved_command_runs(env):
    client, cfg = env
    (cfg.workspace_root / "proj" / "junk").mkdir()

    async def approve(appr):
        await client.decide(appr["id"], True)
        return "approved"

    cmd = "rmdir /s /q junk" if sys.platform == "win32" else "rm -rf junk"
    rt, _ = runtime(client, [say("p"), call("run_command", command=cmd), call("finish", status="done", summary="ok")])
    rt.approval_waiter = approve
    asyncio.run(rt.run("x"))
    assert not (cfg.workspace_root / "proj" / "junk").exists()


def test_context_overflow_compacts_and_retries(env):
    client, _ = env
    rt, events = runtime(client, [say("p"), ModelError(ErrorKind.CONTEXT_LENGTH, "too long"),
                                  call("finish", status="done", summary="ok")])
    out = asyncio.run(rt.run("x"))
    assert out.status == "done_unverified"
    assert any(t == "context_compacted" for t, _ in events)


def test_model_server_down_fails_honestly(env):
    client, _ = env
    down = ModelError(ErrorKind.CONNECTION, "connection refused")
    rt, events = runtime(client, [say("p"), down, down, down])
    out = asyncio.run(rt.run("x"))
    assert out.status == "failed" and out.error["kind"] == "connection"


def test_text_only_replies_end_incomplete_not_done(env):
    client, _ = env
    rt, _ = runtime(client, [say("p"), say("The task is done."), say("The task is done."), say("The task is done.")])
    out = asyncio.run(rt.run("x"))
    assert out.status == "incomplete" and out.error["kind"] == "no_finish"


def test_iteration_limit(env):
    client, _ = env
    rt, _ = runtime(client, [say("p")] + [call("list_files")] * 10, max_iterations=3)
    assert asyncio.run(rt.run("x")).status == "incomplete"


def test_exec_machine_disconnect_fails(env):
    _, _ = env
    dead = ExecClient("http://127.0.0.1:9", TOKEN)
    events = []
    rt = AgentRuntime(ScriptedAdapter([say("p"), call("list_files")]), Toolbox(dead, "proj"),
                      lambda t, d: events.append((t, d)))
    out = asyncio.run(rt.run("x"))
    assert out.status == "failed" and out.error["kind"] == "exec_unreachable"


def test_small_context_history_is_compacted(env):
    client, _ = env
    big = call("run_command", command=f'{PY} -c "print(\'x\' * 3000)"')
    rt, events = runtime(client, [say("p")] + [big] * 6 + [call("finish", status="done", summary="ok")])
    rt.ctx = 3000
    rt.adapter.context_window = 3000
    out = asyncio.run(rt.run("x"))
    assert out.status == "done_unverified"
    assert any(t == "context_compacted" for t, _ in events)
    from engine.models.base import estimate_tokens
    assert estimate_tokens(rt.adapter.calls[-1]) < 3000


def test_reply_budget_fits_small_window(env):
    """4k-token model with the default 2k reply limit: requests must still fit (seen live with nemotron-mini)."""
    client, _ = env
    big = call("run_command", command=f'{PY} -c "print(\'y\' * 5000)"')
    rt, events = runtime(client, [say("p")] + [big] * 8 + [call("finish", status="done", summary="ok")],
                         max_reply_tokens=2048)
    rt.ctx = rt.adapter.context_window = 4096
    out = asyncio.run(rt.run("x"))
    assert out.status == "done_unverified", out
    from engine.models.base import estimate_tokens
    from engine.runtime.tools import SPECS
    for msgs, kw in zip(rt.adapter.calls[1:], rt.adapter.kwargs[1:]):
        assert estimate_tokens(msgs, SPECS) + kw["max_tokens"] <= 4096
