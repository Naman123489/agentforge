"""Versioned, modular system prompts.

    from engine.prompts import compose
    p = compose("backend")            # version from AF_PROMPT_VERSION_BACKEND / AF_PROMPT_VERSION / roles.toml default
    p.text, p.version, p.digest

Prompts are built from reusable instruction modules (modules/<area>/<name>.md) listed per role and version in
roles.toml, so a change to a shared rule is made once and every version stays reproducible for evaluation.
"""

from __future__ import annotations

import hashlib
import os
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).parent


@dataclass(frozen=True)
class Prompt:
    role: str
    version: str
    modules: tuple[str, ...]
    text: str

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()[:12]


@lru_cache(maxsize=1)
def _roles() -> dict:
    return tomllib.loads((HERE / "roles.toml").read_text(encoding="utf-8"))


@lru_cache(maxsize=64)
def _module(name: str) -> str:
    p = (HERE / "modules" / f"{name}.md").resolve()
    if not p.is_relative_to((HERE / "modules").resolve()):
        raise ValueError(f"bad module name {name!r}")
    return p.read_text(encoding="utf-8").replace("\r\n", "\n")  # checkouts with CRLF must not change prompts


def versions(role: str) -> list[str]:
    return sorted(_roles().get(role, {})) if role != "defaults" else []


def current_version(role: str) -> str:
    from engine.router import (
        overrides,  # dashboard preference; environment variables win
    )
    v = (os.environ.get(f"AF_PROMPT_VERSION_{role.upper()}") or os.environ.get("AF_PROMPT_VERSION")
         or overrides.prompt_version(role) or (_roles().get("defaults") or {}).get(role) or _roles()["default"])
    if v not in _roles().get(role, {}):
        raise ValueError(f"unknown prompt version {v!r} for {role}; available: {versions(role)}")
    return v


def compose(role: str, version: str | None = None) -> Prompt:
    v = version or current_version(role)
    mods = tuple(_roles()[role][v]["modules"])
    return Prompt(role, v, mods, "".join(_module(m) for m in mods))


def catalog() -> dict:
    """Roles, versions and module lists (for the dashboard's model/prompt configuration view)."""
    out = {}
    for role, vs in _roles().items():
        if isinstance(vs, dict) and role != "defaults":
            out[role] = {"current": current_version(role),
                         "versions": {v: {"modules": spec["modules"], "digest": compose(role, v).digest}
                                      for v, spec in vs.items()}}
    return out
