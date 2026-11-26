"""Server-side, write-only secret store for user-supplied credentials (database tokens, MCP server tokens).

- Values are written through the API and read only by server code that needs them; the API returns
  {"set": true, "hint": "…abcd"} and never the value.
- A credential can instead reference an environment variable: "env:SUPABASE_ACCESS_TOKEN" (env-var management).
- File: <data root>/secrets/secrets.json (data/ is git-ignored), written atomically, owner-only permissions where the
  OS supports them. On Windows the file inherits the user's profile ACLs.
- Values are never logged; `redact()` scrubs known values from any text before it leaves the server.
"""

from __future__ import annotations

import json
import os
import re
import secrets as _secrets
import threading
from pathlib import Path

REF_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{2,80}$")
ENV_RE = re.compile(r"^env:([A-Z_][A-Z0-9_]{1,80})$")
BLOCKED_ENV = {"NEBIUS_API_KEY", "GITHUB_TOKEN", "AF_PLATFORM_TOKEN"}  # platform credentials are never lent out


class SecretError(ValueError):
    pass


class SecretStore:
    def __init__(self, root: Path):
        self.dir = Path(root) / "secrets"
        self.path = self.dir / "secrets.json"
        self._lock = threading.Lock()

    def _read(self) -> dict[str, str]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict[str, str]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)

    @staticmethod
    def new_ref(prefix: str) -> str:
        return f"{prefix}:{_secrets.token_hex(6)}"

    def put(self, ref: str, value: str) -> dict:
        if not REF_RE.match(ref):
            raise SecretError("invalid secret reference")
        value = (value or "").strip()
        if not value or len(value) > 8192 or any(c in value for c in "\r\n\0"):
            raise SecretError("the credential is empty or malformed")
        m = ENV_RE.match(value)
        if m and m.group(1) in BLOCKED_ENV:
            raise SecretError(f"{m.group(1)} is a platform credential and cannot be used here")
        with self._lock:
            data = self._read()
            data[ref] = value
            self._write(data)
        return self.describe(ref)

    def get(self, ref: str | None) -> str | None:
        """Server-side use only. Resolves env: references at call time."""
        if not ref:
            return None
        v = self._read().get(ref)
        if v is None:
            return None
        m = ENV_RE.match(v)
        if m:
            return None if m.group(1) in BLOCKED_ENV else (os.environ.get(m.group(1)) or None)
        return v

    def delete(self, ref: str | None) -> None:
        if not ref:
            return
        with self._lock:
            data = self._read()
            if data.pop(ref, None) is not None:
                self._write(data)

    def describe(self, ref: str | None) -> dict:
        """Public view: whether it is set and where it comes from, never the value."""
        raw = self._read().get(ref or "")
        if raw is None:
            return {"set": False, "source": None, "hint": None}
        m = ENV_RE.match(raw)
        if m:
            return {"set": bool(os.environ.get(m.group(1))), "source": f"env:{m.group(1)}", "hint": None}
        return {"set": True, "source": "stored", "hint": "…" + raw[-4:] if len(raw) >= 12 else "…"}

    def redact(self, text: str) -> str:
        for v in self._read().values():
            if len(v) >= 6 and not ENV_RE.match(v):
                text = text.replace(v, "[REDACTED]")
        return text
