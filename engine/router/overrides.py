"""User routing preferences set from the dashboard: preferred slot per task type and prompt version per role.

Only the three configured slots (A/B/C) can be chosen, so a preference can never route to a model outside the profile
(and every profile model already passed the banned-origin check in RouterConfig). Stored as JSON next to the runs.
Environment variables still win over these preferences (AF_PROMPT_VERSION*, explicit profile choices in code).
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .config import Slot

_lock = threading.Lock()
_state: dict = {"slots": {}, "prompts": {}}
_path: Path | None = None


def load(path: Path) -> dict:
    global _path, _state
    _path = Path(path)
    try:
        data = json.loads(_path.read_text(encoding="utf-8")) if _path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    with _lock:
        _state = {"slots": dict(data.get("slots") or {}), "prompts": dict(data.get("prompts") or {})}
    return snapshot()


def snapshot() -> dict:
    with _lock:
        return json.loads(json.dumps(_state))


def update(slots: dict[str, str | None] | None = None, prompts: dict[str, str | None] | None = None) -> dict:
    from engine.prompts import versions

    from .task import TaskType
    with _lock:
        for k, v in (slots or {}).items():
            TaskType(k)  # ValueError for unknown task types
            if v is None:
                _state["slots"].pop(k, None)
            else:
                _state["slots"][k] = Slot(v).value
        for role, v in (prompts or {}).items():
            if v is None:
                _state["prompts"].pop(role, None)
            elif v not in versions(role):
                raise ValueError(f"unknown prompt version {v!r} for {role}")
            else:
                _state["prompts"][role] = v
        if _path is not None:
            _path.parent.mkdir(parents=True, exist_ok=True)
            tmp = _path.with_suffix(".tmp")
            tmp.write_text(json.dumps(_state, indent=1), encoding="utf-8")
            os.replace(tmp, _path)
    return snapshot()


def preferred_slot(task_type: str) -> Slot | None:
    v = _state["slots"].get(task_type)
    return Slot(v) if v else None


def prompt_version(role: str) -> str | None:
    return _state["prompts"].get(role)
