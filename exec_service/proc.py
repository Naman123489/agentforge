"""Real process execution: one-shot commands with timeouts, and long-running background processes (dev servers).

Every child gets its own process group so a timeout or cancel kills the whole tree (npm -> node -> vite ...).
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

SAFE_ENV = ("PATH", "PATHEXT", "HOME", "USERPROFILE", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP",
            "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "SHELL", "USER", "USERNAME", "LOGNAME", "APPDATA",
            "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
            "CUDA_HOME", "CUDA_VISIBLE_DEVICES", "LD_LIBRARY_PATH", "NODE_OPTIONS")
IS_WIN = os.name == "nt"


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Scrubbed environment: no service secrets, no provider keys reach model-written commands."""
    env = {k: v for k, v in os.environ.items() if k.upper() in SAFE_ENV}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["CI"] = "1"  # npm/vite/jest: no interactive prompts, no watch mode by default
    env.pop("VIRTUAL_ENV", None)
    for k, v in (extra or {}).items():
        env[k] = v
    return env


def build_argv(argv: list[str] | None, shell: str | None) -> list[str] | str:
    if shell is not None:
        # Windows: one command-line string; `/s /c "..."` makes cmd strip only the outer quotes, so quoted paths
        # with spaces inside the command survive (a list would be re-quoted by list2cmdline with \" escapes).
        return f'cmd.exe /d /s /c "{shell}"' if IS_WIN else ["/bin/sh", "-c", shell]
    if not argv:
        raise ValueError("argv or shell is required")
    return list(argv)


def _popen_kwargs() -> dict:
    if IS_WIN:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def kill_tree(p: subprocess.Popen) -> None:
    if p.poll() is not None:
        return
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=15)
        else:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        p.kill()
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _cap(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = limit // 4
    return text[:head] + f"\n... [{len(text) - limit} chars omitted] ...\n" + text[-(limit - head):], True


@dataclass
class Running:
    id: str
    proc: subprocess.Popen
    started: float
    cancelled: bool = False


class Executor:
    def __init__(self, max_concurrent: int, max_output_chars: int):
        self.max_output = max_output_chars
        self._sem = threading.BoundedSemaphore(max_concurrent)
        self._running: dict[str, Running] = {}
        self._cancel_early: set[str] = set()  # cancel arrived before the process was spawned
        self._lock = threading.Lock()

    def run(self, argv: list[str] | str, cwd: Path, timeout_s: float, env: dict[str, str], exec_id: str | None = None,
            stdin: str | None = None) -> dict:
        exec_id = exec_id or f"exe_{uuid.uuid4().hex[:12]}"
        if not self._sem.acquire(timeout=30):
            return {"exec_id": exec_id, "exit_code": None, "stdout": "", "stderr": "", "timed_out": False,
                    "error": "busy: too many concurrent commands", "duration_s": 0.0}
        t0 = time.monotonic()
        try:
            try:
                p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_popen_kwargs())
            except FileNotFoundError:
                prog = argv[0] if isinstance(argv, list) else argv
                return {"exec_id": exec_id, "exit_code": 127, "stdout": "", "stderr": f"command not found: {prog}",
                        "timed_out": False, "error": "command_not_found", "duration_s": 0.0}
            except OSError as e:
                return {"exec_id": exec_id, "exit_code": None, "stdout": "", "stderr": str(e), "timed_out": False,
                        "error": "spawn_failed", "duration_s": 0.0}
            r = Running(exec_id, p, time.time())
            with self._lock:
                self._running[exec_id] = r
                early = exec_id in self._cancel_early
                self._cancel_early.discard(exec_id)
            if early:
                r.cancelled = True
                kill_tree(p)
            timed_out = False
            try:
                out, err = p.communicate(input=stdin.encode() if stdin is not None else None, timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                kill_tree(p)
                out, err = p.communicate()
            finally:
                with self._lock:
                    self._running.pop(exec_id, None)
            so, t1 = _cap(out.decode("utf-8", errors="replace"), self.max_output)
            se, t2 = _cap(err.decode("utf-8", errors="replace"), self.max_output // 2)
            return {"exec_id": exec_id, "exit_code": p.returncode, "stdout": so, "stderr": se, "timed_out": timed_out,
                    "cancelled": r.cancelled, "truncated": t1 or t2, "duration_s": round(time.monotonic() - t0, 3),
                    "error": "timeout" if timed_out else ("cancelled" if r.cancelled else None)}
        finally:
            self._sem.release()

    def cancel(self, exec_id: str) -> bool:
        with self._lock:
            r = self._running.get(exec_id)
            if not r:
                self._cancel_early.add(exec_id)  # the request may still be on its way to Popen
                return False
        r.cancelled = True
        kill_tree(r.proc)
        return True

    def running(self) -> list[dict]:
        with self._lock:
            return [{"exec_id": r.id, "pid": r.proc.pid, "running_s": round(time.time() - r.started, 1)}
                    for r in self._running.values()]


@dataclass
class Background:
    id: str
    workspace: str
    argv: list[str]
    proc: subprocess.Popen
    log: Path
    started_at: float = field(default_factory=time.time)

    def public(self, tail: int = 0) -> dict:
        d = {"id": self.id, "workspace": self.workspace, "command": self.argv if isinstance(self.argv, str) else " ".join(self.argv),
             "pid": self.proc.pid, "running": self.proc.poll() is None, "exit_code": self.proc.poll(),
             "uptime_s": round(time.time() - self.started_at, 1)}
        if tail:
            d["log_tail"] = read_tail(self.log, tail)
        return d


def read_tail(path: Path, chars: int) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - chars))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


class ProcessManager:
    MAX = 8

    def __init__(self, log_dir: Path):
        self.log_dir = log_dir
        self._procs: dict[str, Background] = {}
        self._lock = threading.Lock()

    def start(self, workspace: str, argv: list[str] | str, cwd: Path, env: dict[str, str]) -> Background:
        with self._lock:
            live = [b for b in self._procs.values() if b.proc.poll() is None]
            if len(live) >= self.MAX:
                raise RuntimeError(f"{self.MAX} background processes already running; stop one first")
        pid = f"bg_{uuid.uuid4().hex[:10]}"
        log = self.log_dir / f"{pid}.log"
        fh = open(log, "wb")
        try:
            p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                 **_popen_kwargs())
        finally:
            fh.close()  # the child keeps its own handle
        b = Background(pid, workspace, argv, p, log)
        with self._lock:
            self._procs[pid] = b
        return b

    def get(self, pid: str) -> Background | None:
        with self._lock:
            return self._procs.get(pid)

    def list(self, workspace: str | None = None) -> list[Background]:
        with self._lock:
            return [b for b in self._procs.values() if workspace is None or b.workspace == workspace]

    def stop(self, pid: str) -> Background | None:
        b = self.get(pid)
        if b:
            kill_tree(b.proc)
        return b

    def stop_all(self) -> None:
        for b in self.list():
            kill_tree(b.proc)

