"""Configuration, secret redaction, audit log and approvals for the execution service."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---- configuration -----------------------------------------------------------------------------------
@dataclass
class ExecConfig:
    workspace_root: Path
    state_dir: Path
    host: str = "127.0.0.1"
    port: int = 8765
    default_timeout_s: float = 120.0
    max_timeout_s: float = 1800.0
    max_output_chars: int = 60_000
    max_file_bytes: int = 2_000_000
    max_concurrent: int = 4
    approval_ttl_s: float = 900.0
    machine_name: str = ""

    @classmethod
    def from_env(cls, env=None) -> ExecConfig:
        env = os.environ if env is None else env
        ws = env.get("AGENTFORGE_LOCAL_WORKSPACE")
        if not ws:
            raise SystemExit("AGENTFORGE_LOCAL_WORKSPACE is not set: the execution service needs a workspace root")
        state = env.get("AGENTFORGE_EXEC_STATE") or str(Path.home() / ".agentforge-exec")
        import platform
        return cls(workspace_root=Path(ws).expanduser().resolve(), state_dir=Path(state).expanduser().resolve(),
                   host=env.get("AGENTFORGE_EXEC_HOST", "127.0.0.1"), port=int(env.get("AGENTFORGE_EXEC_PORT", "8765")),
                   machine_name=env.get("AGENTFORGE_EXEC_MACHINE_NAME") or platform.node())

    def prepare(self) -> None:
        if self.state_dir == self.workspace_root or self.state_dir.is_relative_to(self.workspace_root):
            raise SystemExit("AGENTFORGE_EXEC_STATE must be outside the workspace root (the agent must not read the token)")
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "proc").mkdir(exist_ok=True)


def load_or_create_token(state_dir: Path) -> str:
    """256-bit bearer token, created on first start with owner-only permissions. Never logged or returned."""
    f = state_dir / "token"
    if f.exists():
        tok = f.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            return tok
    tok = secrets.token_urlsafe(32)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(tok)
    return tok


# ---- secret redaction ----------------------------------------------------------------------------------
_PATTERNS = [
    re.compile(r"\b(sk|rk|pk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
]
SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)", re.IGNORECASE)


class Redactor:
    def __init__(self, extra: list[str] | None = None, env=None):
        env = os.environ if env is None else env
        vals = [v for k, v in env.items() if SECRET_ENV.search(k) and v and len(v) >= 8]
        self.literals = sorted({*(extra or []), *vals}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        if not text:
            return text
        for lit in self.literals:
            text = text.replace(lit, "[REDACTED]")
        for rx in _PATTERNS:
            text = rx.sub(lambda m: (m.group(1) if (m.group(1) or "").lower().startswith("bearer") else "")
                          + "[REDACTED]", text) if rx.groups else rx.sub("[REDACTED]", text)
        return text


# ---- audit log -------------------------------------------------------------------------------------------
class AuditLog:
    def __init__(self, path: Path, redact: Redactor):
        self.path, self.redact = path, redact
        self._lock = threading.Lock()

    def write(self, **entry) -> None:
        entry = {"at": now_iso(), **entry}
        line = self.redact(json.dumps(entry, default=str))
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def tail(self, n: int = 100) -> list[dict]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-n:]
        except OSError:
            return []
        return [json.loads(x) for x in lines if x.strip()]


# ---- approvals -------------------------------------------------------------------------------------------
def request_fingerprint(**parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class Approval:
    id: str
    workspace: str
    action: str           # exec | delete | write | move
    summary: str          # what will run, shown to the user
    reasons: list[str]
    fingerprint: str
    created_at: str = field(default_factory=now_iso)
    expires: float = 0.0
    status: str = "pending"  # pending | approved | denied | used | expired
    decided_at: str | None = None

    def public(self) -> dict:
        d = asdict(self)
        d.pop("fingerprint")
        d["expires_in_s"] = max(0, round(self.expires - time.time()))
        return d


class Approvals:
    """One approval authorises exactly one identical request (same fingerprint), once, before it expires."""

    def __init__(self, ttl_s: float):
        self.ttl_s = ttl_s
        self._items: dict[str, Approval] = {}
        self._lock = threading.Lock()

    def _expire(self) -> None:
        t = time.time()
        for a in self._items.values():
            if a.status in ("pending", "approved") and t > a.expires:
                a.status = "expired"

    def request(self, workspace: str, action: str, summary: str, reasons: list[str], fingerprint: str) -> Approval:
        with self._lock:
            self._expire()
            for a in self._items.values():  # the same request asked twice -> same pending approval
                if a.fingerprint == fingerprint and a.status == "pending":
                    return a
            a = Approval(id=f"apr_{uuid.uuid4().hex[:12]}", workspace=workspace, action=action, summary=summary[:2000],
                         reasons=reasons, fingerprint=fingerprint, expires=time.time() + self.ttl_s)
            self._items[a.id] = a
            return a

    def decide(self, aid: str, approve: bool) -> Approval:
        with self._lock:
            self._expire()
            a = self._items.get(aid)
            if not a:
                raise KeyError(aid)
            if a.status != "pending":
                raise ValueError(f"approval is {a.status}")
            a.status, a.decided_at = ("approved" if approve else "denied"), now_iso()
            return a

    def consume(self, aid: str | None, fingerprint: str) -> Approval | None:
        """Return the approval if `aid` approves exactly this request; mark it used."""
        if not aid:
            return None
        with self._lock:
            self._expire()
            a = self._items.get(aid)
            if a and a.status == "approved" and a.fingerprint == fingerprint:
                a.status = "used"
                return a
            return None

    def get(self, aid: str) -> Approval | None:
        with self._lock:
            self._expire()
            return self._items.get(aid)

    def list(self, status: str | None = None) -> list[dict]:
        with self._lock:
            self._expire()
            return [a.public() for a in self._items.values() if status is None or a.status == status]
