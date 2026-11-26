"""The local agent's tools. Every tool acts on one workspace through the execution service; nothing is simulated.

A tool returns a ToolOutcome: `ok`, the text the model sees (truncated to fit its context), and structured data
for the trace/UI. Errors are outcomes too (ok=False with an error kind), so the loop can recover from them.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from engine.local.exec_client import (
    ApprovalRequired,
    ExecClient,
    ExecRequestError,
    ExecUnavailable,
)
from engine.models.types import ToolSpec


@dataclass
class ToolOutcome:
    ok: bool
    content: str
    data: dict = field(default_factory=dict)
    error: str | None = None
    approval: dict | None = None  # set when the service needs the user's approval first


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}

SPECS: list[ToolSpec] = [
    ToolSpec("list_files", "List files and folders in the workspace (relative paths).",
             _obj({"path": S, "depth": I}, [])),
    ToolSpec("read_file", "Read a text file. Returns numbered lines; use offset/limit for long files.",
             _obj({"path": S, "offset": I, "limit": I}, ["path"])),
    ToolSpec("write_file", "Create a file or replace its whole content.",
             _obj({"path": S, "content": S}, ["path", "content"])),
    ToolSpec("edit_file", "Replace exact text in a file. Give old/new for one edit, or edits=[{old,new}] for several "
                          "(all succeed or none). `old` must match the file exactly once.",
             _obj({"path": S, "old": S, "new": S, "replace_all": B,
                   "edits": {"type": "array", "items": _obj({"old": S, "new": S, "replace_all": B}, ["old", "new"])}},
                  ["path"])),
    ToolSpec("search_files", "Search file contents for text (or a regex if regex=true).",
             _obj({"pattern": S, "regex": B, "glob": S}, ["pattern"])),
    ToolSpec("run_command", "Run a shell command in the workspace and wait for it (tests, installs, git, builds). "
                            "Returns exit code and output. Do not use it for servers that never exit.",
             _obj({"command": S, "cwd": S, "timeout_s": I}, ["command"])),
    ToolSpec("start_process", "Start a long-running command in the background (dev server). Returns a process id.",
             _obj({"command": S, "cwd": S}, ["command"])),
    ToolSpec("process_output", "Show status and recent output of a background process.", _obj({"id": S}, ["id"])),
    ToolSpec("stop_process", "Stop a background process.", _obj({"id": S}, ["id"])),
    ToolSpec("http_get", "HTTP GET http://127.0.0.1:<port><path> on the execution machine (check a dev server).",
             _obj({"port": I, "path": S}, ["port"])),
    ToolSpec("git_status", "Show git status (branch and changed files) of the workspace.", _obj({}, [])),
    ToolSpec("git_diff", "Show the uncommitted diff (optionally of one path; staged=true for the staged diff).",
             _obj({"path": S, "staged": B}, [])),
    ToolSpec("git_commit", "Stage files (all changes if paths is empty) and commit them with a message.",
             _obj({"message": S, "paths": {"type": "array", "items": S}}, ["message"])),
    ToolSpec("update_plan", "Replace your plan (short numbered steps) when it changes.", _obj({"plan": S}, ["plan"])),
    ToolSpec("finish", "Call when the task is done or cannot be done. status: done | failed | blocked. Give "
                       "verify_command (e.g. the test command) when one proves the result.",
             _obj({"status": {"type": "string", "enum": ["done", "failed", "blocked"]}, "summary": S,
                   "verify_command": S}, ["status", "summary"])),
]
SPEC_BY_NAME = {t.name: t for t in SPECS}
CONTROL_TOOLS = {"update_plan", "finish"}


def _numbered(text: str, offset: int) -> str:
    return "".join(f"{offset + i + 1:>5}| {line}" for i, line in enumerate(text.splitlines(keepends=True)))


class Toolbox:
    def __init__(self, client: ExecClient, workspace: str, obs_chars: int = 6000, tool_timeout_s: float = 300.0):
        self.client = client
        self.ws = workspace
        self.obs_chars = obs_chars
        self.tool_timeout_s = tool_timeout_s
        self.current_exec_id: str | None = None
        self.started_processes: list[str] = []

    @property
    def specs(self) -> list[ToolSpec]:
        return SPECS

    def clip(self, text: str, limit: int | None = None) -> str:
        limit = limit or self.obs_chars
        if len(text) <= limit:
            return text
        head = limit // 3
        return text[:head] + f"\n...[{len(text) - limit} chars cut]...\n" + text[-(limit - head):]

    async def call(self, name: str, args: dict, approval_id: str | None = None) -> ToolOutcome:
        fn = getattr(self, f"_t_{name}", None)
        if fn is None or name in CONTROL_TOOLS:
            return ToolOutcome(False, f"unknown tool {name!r}", error="unknown_tool")
        try:
            return await fn(approval_id=approval_id, **args)
        except TypeError as e:
            return ToolOutcome(False, f"bad arguments for {name}: {e}", error="bad_arguments")
        except ApprovalRequired as e:
            return ToolOutcome(False, f"waiting for user approval: {e.message}", error="approval_required",
                               approval=e.approval)
        except ExecRequestError as e:
            return ToolOutcome(False, f"{name} failed: {e.error}: {e.message}", error=e.error, data={"status": e.status})
        except ExecUnavailable:
            raise  # the execution machine is gone: the loop stops, it does not "recover" from that

    # ---- filesystem -------------------------------------------------------------------------------------
    async def _t_list_files(self, path: str = ".", depth: int = 2, approval_id=None) -> ToolOutcome:
        r = await self.client.tree(self.ws, path, depth=max(1, min(depth, 4)))
        lines = [e["path"] + ("/" if e["type"] == "dir" else "") + (" (skipped)" if e.get("skipped") else "")
                 for e in r["entries"]]
        return ToolOutcome(True, self.clip("\n".join(lines) or "(empty)"), {"count": len(lines)})

    async def _t_read_file(self, path: str, offset: int = 0, limit: int = 200, approval_id=None) -> ToolOutcome:
        r = await self.client.read(self.ws, path, offset=max(0, offset), limit=max(1, min(limit, 1000)))
        if r.get("binary"):
            return ToolOutcome(True, f"{path} is a binary file ({r['size']} bytes)", {"path": path})
        more = f"\n[lines {offset + 1}-{offset + limit} of {r['total_lines']}; use offset to read more]" if r["truncated"] else ""
        return ToolOutcome(True, self.clip(_numbered(r["content"], offset) + more) or "(empty file)",
                           {"path": r["path"], "lines": r["total_lines"]})

    async def _t_write_file(self, path: str, content: str, approval_id=None) -> ToolOutcome:
        r = await self.client.write(self.ws, path, content, approval_id=approval_id)
        return ToolOutcome(True, f"{'created' if r['created'] else 'overwrote'} {r['path']} ({r['bytes']} bytes)", r)

    async def _t_edit_file(self, path: str, old: str | None = None, new: str | None = None, replace_all: bool = False,
                           edits: list | None = None, approval_id=None) -> ToolOutcome:
        ops = list(edits or [])
        if old is not None:
            ops.insert(0, {"old": old, "new": new if new is not None else "", "replace_all": replace_all})
        if not ops:
            return ToolOutcome(False, "edit_file needs old/new or edits", error="bad_arguments")
        r = await self.client.edit(self.ws, path, ops)
        return ToolOutcome(True, f"edited {r['path']}: {len(r['applied'])} edit(s) applied", r)

    async def _t_search_files(self, pattern: str, regex: bool = False, glob: str | None = None,
                              approval_id=None) -> ToolOutcome:
        r = await self.client.search(self.ws, pattern, regex=regex, glob=glob)
        lines = [f"{m['path']}:{m['line']}: {m['text']}" for m in r["matches"]]
        return ToolOutcome(True, self.clip("\n".join(lines) or "no matches"), {"matches": len(lines)})

    # ---- terminal -----------------------------------------------------------------------------------------
    async def _t_run_command(self, command: str, cwd: str = ".", timeout_s: int | None = None,
                             approval_id=None) -> ToolOutcome:
        self.current_exec_id = f"exe_{uuid.uuid4().hex[:12]}"
        r = await self.client.exec(self.ws, shell=command, cwd=cwd,
                                   timeout_s=min(timeout_s or self.tool_timeout_s, self.tool_timeout_s),
                                   approval_id=approval_id, exec_id=self.current_exec_id)
        self.current_exec_id = None  # kept on cancellation so the runtime can kill the command remotely
        out = r.get("stdout", "")
        if r.get("stderr"):
            out += ("\n" if out else "") + "[stderr]\n" + r["stderr"]
        status = "timed out" if r.get("timed_out") else (r.get("error") or f"exit code {r.get('exit_code')}")
        ok = r.get("exit_code") == 0 and not r.get("timed_out")
        data = {"command": command, "cwd": r.get("cwd"), "exit_code": r.get("exit_code"), "timed_out": r.get("timed_out"),
                "duration_s": r.get("duration_s"), "stdout": r.get("stdout", "")[-20000:],
                "stderr": r.get("stderr", "")[-10000:]}
        return ToolOutcome(ok, self.clip(f"$ {command}\n[{status}, {r.get('duration_s')}s]\n{out}".rstrip()), data,
                           error=None if ok else ("timeout" if r.get("timed_out") else "nonzero_exit"))

    async def _t_start_process(self, command: str, cwd: str = ".", approval_id=None) -> ToolOutcome:
        r = await self.client.start_process(self.ws, shell=command, cwd=cwd, approval_id=approval_id)
        self.started_processes.append(r["id"])
        return ToolOutcome(True, f"started process {r['id']} (pid {r['pid']}). Use process_output to see its log.", r)

    async def _t_process_output(self, id: str, approval_id=None) -> ToolOutcome:
        r = await self.client.process(self.ws, id, tail=self.obs_chars)
        state = "running" if r["running"] else f"exited with code {r['exit_code']}"
        return ToolOutcome(True, self.clip(f"process {id}: {state}\n{r.get('log_tail', '')}"), {"running": r["running"]})

    async def _t_stop_process(self, id: str, approval_id=None) -> ToolOutcome:
        r = await self.client.stop_process(self.ws, id)
        return ToolOutcome(True, f"process {id} stopped", r)

    # ---- git (argv, no shell; push/reset/clean stay behind approval via run_command) --------------------------
    async def _git(self, argv: list[str]) -> dict:
        return await self.client.exec(self.ws, argv=["git", *argv], timeout_s=60)

    async def _t_git_status(self, approval_id=None) -> ToolOutcome:
        r = await self._git(["status", "--short", "--branch"])
        ok = r.get("exit_code") == 0
        return ToolOutcome(ok, self.clip((r.get("stdout") or "") + (r.get("stderr") or "")) or "clean",
                           {"exit_code": r.get("exit_code")}, error=None if ok else "git_failed")

    async def _t_git_diff(self, path: str | None = None, staged: bool = False, approval_id=None) -> ToolOutcome:
        r = await self._git(["diff", *(["--staged"] if staged else []), *(["--", path] if path else [])])
        ok = r.get("exit_code") == 0
        return ToolOutcome(ok, self.clip(r.get("stdout") or "(no changes)") if ok else self.clip(r.get("stderr", "")),
                           {"exit_code": r.get("exit_code")}, error=None if ok else "git_failed")

    async def _t_git_commit(self, message: str, paths: list | None = None, approval_id=None) -> ToolOutcome:
        if not message.strip():
            return ToolOutcome(False, "commit message is empty", error="bad_arguments")
        add = await self._git(["add", "--", *paths] if paths else ["add", "-A"])
        if add.get("exit_code") != 0:
            return ToolOutcome(False, self.clip(f"git add failed:\n{add.get('stderr', '')}"), error="git_failed")
        who = await self._git(["config", "user.email"])
        identity = [] if (who.get("stdout") or "").strip() else \
            ["-c", "user.name=AgentForge local agent", "-c", "user.email=agent@localhost"]  # only if none configured
        r = await self._git([*identity, "commit", "-m", message])
        ok = r.get("exit_code") == 0
        out = (r.get("stdout") or "") + (r.get("stderr") or "")
        return ToolOutcome(ok, self.clip(out.strip()), {"exit_code": r.get("exit_code")},
                           error=None if ok else "git_failed")

    async def _t_http_get(self, port: int, path: str = "/", approval_id=None) -> ToolOutcome:
        r = await self.client.http_check(port, path if path.startswith("/") else "/" + path)
        if not r.get("ok"):
            return ToolOutcome(False, f"GET {r['url']} failed: {r.get('error')}", r, error="http_failed")
        return ToolOutcome(r["status"] < 400, self.clip(f"GET {r['url']} -> HTTP {r['status']}\n{r.get('body_head', '')}"),
                           r, error=None if r["status"] < 400 else "http_error")

    async def stop_all_processes(self) -> None:
        for pid in self.started_processes:
            try:
                await self.client.stop_process(self.ws, pid)
            except Exception:  # noqa: BLE001 - best effort on cancel
                pass


def summarize_args(args: dict[str, Any], limit: int = 300) -> str:
    s = json.dumps({k: (v if not isinstance(v, str) or len(v) < 120 else v[:117] + "...") for k, v in args.items()})
    return s[:limit]
