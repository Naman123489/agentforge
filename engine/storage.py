"""Storage roots for the two execution modes (docs/HYBRID_LOCAL_PLAN.md section 7).

Cloud and local data live in physically separate directory trees:

    AGENTFORGE_CLOUD_ROOT       default <repo>/data        runs/, ledger.json (today's layout, nothing moves)
    AGENTFORGE_LOCAL_ROOT       default <repo>/data-local  endpoints.json, models/, sessions/, mcp.json
    AGENTFORGE_LOCAL_WORKSPACE  set on the execution machine (exec_service); projects the local agent edits

Nothing copies or moves data between the roots, and `validate()` refuses roots that are equal or nested.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Mode = Literal["cloud", "local"]
MODES: tuple[Mode, ...] = ("cloud", "local")
REPO_ROOT = Path(__file__).resolve().parents[1]


class StorageError(ValueError):
    pass


class ModeMismatch(StorageError):
    """An operation tried to use a record of one mode from the other mode."""


@dataclass(frozen=True)
class StorageRoots:
    cloud: Path
    local: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> StorageRoots:
        env = os.environ if env is None else env
        cloud = Path(env.get("AGENTFORGE_CLOUD_ROOT") or REPO_ROOT / "data")
        local = Path(env.get("AGENTFORGE_LOCAL_ROOT") or REPO_ROOT / "data-local")
        roots = cls(cloud.expanduser().resolve(), local.expanduser().resolve())
        roots.validate()
        return roots

    def validate(self) -> None:
        a, b = self.cloud, self.local
        if a == b or a.is_relative_to(b) or b.is_relative_to(a):
            raise StorageError(f"cloud root {a} and local root {b} must be separate, non-nested directories")

    def root(self, mode: Mode) -> Path:
        if mode not in MODES:
            raise StorageError(f"unknown mode {mode!r}")
        return self.cloud if mode == "cloud" else self.local

    # cloud layout (unchanged from before the hybrid work)
    @property
    def cloud_runs(self) -> Path:
        return self.cloud / "runs"

    @property
    def cloud_ledger(self) -> Path:
        return self.cloud / "ledger.json"

    # local layout
    @property
    def local_sessions(self) -> Path:
        return self.local / "sessions"

    @property
    def local_endpoints(self) -> Path:
        return self.local / "endpoints.json"

    @property
    def local_models(self) -> Path:
        return self.local / "models"

    def mode_of(self, path: Path) -> Mode | None:
        """Which root a path belongs to (None: neither)."""
        p = Path(path).resolve()
        if p.is_relative_to(self.cloud):
            return "cloud"
        if p.is_relative_to(self.local):
            return "local"
        return None

    def require(self, path: Path, mode: Mode) -> Path:
        """Raise ModeMismatch unless `path` is inside the root of `mode`."""
        actual = self.mode_of(path)
        if actual != mode:
            raise ModeMismatch(f"{path} belongs to {actual or 'no'} storage, not {mode}")
        return Path(path)
