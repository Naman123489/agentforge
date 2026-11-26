"""Secret scanner: provider key formats, private keys, credentials in URLs, and high-entropy assignments.

Evidence is always masked (first 4 characters + length); the secret itself is never stored or returned.
"""

from __future__ import annotations

import base64
import json
import math
import re
from pathlib import Path

from ..models import Finding, Severity
from .base import finding, iter_files, mask, read_text, rel

TOOL = "secret_scan"

# (rule id, name, regex, severity)
PATTERNS: list[tuple[str, str, re.Pattern, Severity]] = [
    ("SEC-AWS", "AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), Severity.CRITICAL),
    ("SEC-GH", "GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{50,}\b"),
     Severity.CRITICAL),
    ("SEC-NV", "NVIDIA / Nebius-style API key", re.compile(r"\bnvapi-[A-Za-z0-9_-]{30,}\b"), Severity.CRITICAL),
    ("SEC-OPENAI", "OpenAI-style secret key", re.compile(r"\bsk-(?:proj-|live-)?[A-Za-z0-9_-]{32,}\b"), Severity.CRITICAL),
    ("SEC-ANTHROPIC", "Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{30,}\b"), Severity.CRITICAL),
    ("SEC-STRIPE", "Stripe live secret key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}\b"), Severity.CRITICAL),
    ("SEC-SLACK", "Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), Severity.HIGH),
    ("SEC-GOOGLE", "Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), Severity.HIGH),
    ("SEC-SUPA-PAT", "Supabase personal access token", re.compile(r"\bsbp_[a-f0-9]{40}\b"), Severity.CRITICAL),
    ("SEC-SUPA-SECRET", "Supabase secret key", re.compile(r"\bsb_secret_[A-Za-z0-9_-]{20,}\b"), Severity.CRITICAL),
    ("SEC-PRIVKEY", "Private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY( BLOCK)?-----"),
     Severity.CRITICAL),
    ("SEC-URLCRED", "Credentials in a connection URL",
     re.compile(r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^\s:/@'\"]+:[^\s@'\"]{3,}@[^\s'\"]+"),
     Severity.HIGH),
]

JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
ASSIGN = re.compile(r"""(?ix)\b([A-Z0-9_]*(?:SECRET|PASSWORD|PASSWD|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY)[A-Z0-9_]*)\b
                        \s*[:=]\s*['"]([^'"\s]{12,})['"]""")
PLACEHOLDER = re.compile(r"(?i)(your|example|changeme|placeholder|dummy|xxx+|<|\$\{|\{\{|test|fake|sample|redacted|\*\*\*)")
FRONTEND_HINT = re.compile(r"(^|/)(frontend|web|client|public|src/(?:components|pages|app))/|\.(tsx|jsx|vue|svelte|html)$")


def entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = {c: s.count(c) for c in set(s)}
    return -sum(n / len(s) * math.log2(n / len(s)) for n in counts.values())


def _jwt_role(token: str) -> str | None:
    try:
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return str(data.get("role")) if isinstance(data, dict) else None
    except (ValueError, IndexError):
        return None


def scan(root: Path) -> list[Finding]:
    out: list[Finding] = []
    for p in iter_files(root):
        r = rel(p, root)
        if r.endswith((".lock", "package-lock.json")) or r.endswith(".example") or "/.env.example" in "/" + r:
            continue
        text = read_text(p)
        if not text:
            continue
        in_frontend = bool(FRONTEND_HINT.search(r))
        env_file = p.name.startswith(".env")
        for rid, name, rx, sev in PATTERNS:
            for m in rx.finditer(text):
                ln = text.count("\n", 0, m.start()) + 1
                out.append(finding(rid, f"{name} in {'frontend code' if in_frontend else 'source'}", "secrets", sev,
                                   f"A value matching the {name} format is committed in {r}." +
                                   (" It ships to every browser that loads the app." if in_frontend else ""),
                                   TOOL, file=r, line=ln, evidence=mask(m.group(0)), confidence="high"))
        for m in JWT.finditer(text):
            role = _jwt_role(m.group(0))
            if role == "service_role":
                ln = text.count("\n", 0, m.start()) + 1
                out.append(finding("SEC-SUPA-SERVICE", "Supabase service-role key", "secrets", Severity.CRITICAL,
                                   f"A JWT with role=service_role (bypasses row-level security) is in {r}."
                                   + (" It is in frontend code: anyone can read and write the whole database."
                                      if in_frontend else ""),
                                   TOOL, file=r, line=ln, evidence=mask(m.group(0)), confidence="high"))
        for m in ASSIGN.finditer(text):
            var, value = m.group(1), m.group(2)
            if PLACEHOLDER.search(value) or entropy(value) < 3.5 or any(rx.search(value) for _, _, rx, _ in PATTERNS):
                continue
            ln = text.count("\n", 0, m.start()) + 1
            sev = Severity.HIGH if (in_frontend or not env_file) else Severity.MEDIUM
            why = ("a .env file; make sure it is git-ignored and never deployed" if env_file
                   else "source code; anyone with the repository can use it")
            out.append(finding("SEC-ASSIGN", f"Hard-coded secret in {var}", "secrets", sev,
                               f"{var} is assigned a high-entropy literal in {why}.", TOOL, file=r, line=ln,
                               evidence=f"{var} = {mask(value)}", confidence="medium"))
    return out
