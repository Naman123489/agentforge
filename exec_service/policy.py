"""Workspace jail and command policy for the execution service.

Two questions are answered here for every request:
  1. Does every path stay inside the workspace?   (resolve_in_workspace; violations are refused, never approved)
  2. Is the action destructive?                   (classify_command / file ops; destructive -> needs user approval)
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path, PureWindowsPath

WORKSPACE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_WIN_DEVICE = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.IGNORECASE)


class PathViolation(ValueError):
    pass


def check_workspace_name(name: str) -> str:
    if not WORKSPACE_NAME.fullmatch(name or "") or name in (".", ".."):
        raise PathViolation("workspace name must be 1-64 chars of letters, digits, '.', '_' or '-'")
    return name


def resolve_in_workspace(root: Path, rel: str | None, *, must_exist: bool = False) -> Path:
    """Resolve a client path against the workspace root. Absolute paths, drive/UNC prefixes, NUL bytes, '..'
    escapes, Windows device names and symlinks that leave the workspace are refused."""
    rel = (rel or ".").strip()
    if "\x00" in rel:
        raise PathViolation("path contains a NUL byte")
    if rel.startswith(("/", "\\")) or PureWindowsPath(rel).drive or re.match(r"^[A-Za-z]:", rel):
        raise PathViolation(f"absolute paths are not allowed: {rel!r} (use a path relative to the workspace)")
    parts = re.split(r"[\\/]+", rel)
    if any(_WIN_DEVICE.match(p) for p in parts if p):
        raise PathViolation(f"reserved device name in path: {rel!r}")
    root_r = root.resolve()
    target = (root_r / rel).resolve()  # follows symlinks, so a link pointing outside is caught below
    if target != root_r and not target.is_relative_to(root_r):
        raise PathViolation(f"path escapes the workspace: {rel!r}")
    if must_exist and not target.exists():
        raise FileNotFoundError(rel)
    return target


def rel_to(root: Path, p: Path) -> str:
    return p.resolve().relative_to(root.resolve()).as_posix() or "."


# ---- command classification ------------------------------------------------------------------------
# Each rule: (regex over the normalised command line, reason). A match means "ask the user first".
DESTRUCTIVE = [
    (r"(^|[\s;&|(])(rm|rmdir)\s+(-[a-z]*[rf][a-z]*\s+|--recursive|--force)", "recursive/forced delete"),
    (r"(^|[\s;&|(])rm\s", "deletes files"),
    (r"(^|[\s;&|(])(del|erase)\s", "deletes files"),
    (r"(^|[\s;&|(])(rd|rmdir)\s+/s", "recursive delete"),
    (r"remove-item\b", "deletes files"),
    (r"\bgit\s+push\b", "publishes commits to a remote"),
    (r"\bgit\s+reset\s+--hard\b", "discards uncommitted work"),
    (r"\bgit\s+clean\b", "deletes untracked files"),
    (r"\bgit\s+checkout\s+(--\s+)?\.(\s|$)", "discards uncommitted changes"),
    (r"\bgit\s+restore\s+(--staged\s+)?\.(\s|$)", "discards uncommitted changes"),
    (r"\bgit\s+branch\s+-D\b", "force-deletes a branch"),
    (r"\bgit\s+(rebase|filter-branch|filter-repo)\b", "rewrites history"),
    (r"\bgit\s+stash\s+(drop|clear)\b", "deletes stashed work"),
    (r"(^|[\s;&|(])sudo\b", "runs as root"),
    (r"(^|[\s;&|(])(su|doas)\s", "switches user"),
    (r"(^|[\s;&|(])(dd|mkfs(\.\w+)?|fdisk|parted|format)\s", "disk-level operation"),
    (r"(^|[\s;&|(])(chmod|chown)\s+(-[a-z]*R|--recursive)", "recursive permission change"),
    (r"(^|[\s;&|(])(shutdown|reboot|halt|poweroff)\b", "power operation"),
    (r"(^|[\s;&|(])(kill|pkill|killall|taskkill)\b", "kills processes"),
    (r"(curl|wget|iwr|invoke-webrequest)\b[^|]*\|\s*(sh|bash|zsh|python\d?|iex|invoke-expression)\b", "pipes a download into a shell"),
    (r"\b(pip|pip3|uv\s+pip)\s+uninstall\b", "uninstalls packages"),
    (r"\b(npm|pnpm|yarn)\s+(uninstall|remove|rm|un)\b", "uninstalls packages"),
    (r"\b(npm|pnpm|yarn)\s+(i|install|add)\b[^;&|]*\s(-g|--global)\b", "global package install"),
    (r"\bdocker\s+(rm|rmi|system\s+prune|volume\s+rm)\b", "deletes containers or images"),
    (r"(^|[\s;&|(])(crontab|systemctl|launchctl|reg)\s", "changes system configuration"),
    (r">\s*/dev/sd", "writes to a block device"),
]
_DESTRUCTIVE = [(re.compile(p, re.IGNORECASE), why) for p, why in DESTRUCTIVE]


def command_line(argv: list[str] | None, shell: str | None) -> str:
    if shell is not None:
        return shell
    return " ".join(shlex.quote(a) for a in (argv or []))


def classify_command(line: str, workspace: Path, cwd: Path) -> list[str]:
    """Reasons this command needs approval (empty list: it may run)."""
    reasons = [why for rx, why in _DESTRUCTIVE if rx.search(line)]
    reasons += _outside_paths(line, workspace, cwd)
    return sorted(set(reasons))


def _outside_paths(line: str, workspace: Path, cwd: Path) -> list[str]:
    """Flag arguments that name paths outside the workspace (absolute or '..'). Heuristic, so it asks rather
    than refuses: the shell itself is not jailed (see docs/EXEC_SERVICE_SECURITY.md)."""
    try:
        tokens = shlex.split(line, posix=os.name != "nt")
    except ValueError:
        tokens = line.split()
    ws = workspace.resolve()
    out = []
    for i, tok in enumerate(tokens):
        tok = tok.strip("'\"")
        for piece in re.split(r"[=,:](?![\\/])", tok) if i else []:
            if not piece or piece.startswith("-") or "://" in piece:
                continue
            looks_abs = piece.startswith(("/", "~")) or bool(re.match(r"^[A-Za-z]:[\\/]", piece))
            if not looks_abs and ".." not in re.split(r"[\\/]", piece):
                continue
            if piece.startswith("/dev/null") or piece.lower() == "nul":
                continue
            try:
                p = Path(os.path.expanduser(piece))
                p = (p if p.is_absolute() else cwd / p).resolve()
            except (OSError, ValueError):
                continue
            if p != ws and not p.is_relative_to(ws):
                out.append(f"refers to a path outside the workspace ({piece})")
    return out


def classify_file_write(rel: str) -> list[str]:
    parts = [p for p in re.split(r"[\\/]+", rel) if p]
    if parts and parts[0] == ".git":
        return ["modifies git internals (.git/)"]
    return []
