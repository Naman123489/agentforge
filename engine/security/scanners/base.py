"""Shared scanner plumbing: which files are scanned, regex rules, and turning a match into a Finding."""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from ..kb import category
from ..models import Finding, Severity

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", "dist", "build",
             ".vite", ".next", ".agentforge", "coverage", ".mypy_cache", "site-packages"}
MAX_BYTES = 1_000_000
TEXT_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".php", ".json", ".toml", ".yaml", ".yml",
                 ".env", ".ini", ".cfg", ".conf", ".sh", ".ps1", ".html", ".htm", ".sql", ".md", ".txt", ".lock",
                 ".dockerfile", ".vue", ".svelte", ".rb", ".go", ".java", ".properties", ".xml"}
TEXT_NAMES = {"Dockerfile", ".env", ".npmrc", ".pypirc", "Procfile", "docker-compose.yml", "requirements.txt"}


def iter_files(root: Path) -> Iterator[Path]:
    """Every text-like file under root, pruning dependency and build folders (never walks node_modules)."""
    root = Path(root)
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for name in sorted(files):
            p = Path(d) / name
            if (p.suffix.lower() in TEXT_SUFFIXES or name in TEXT_NAMES or name.startswith(".env")
                    or name.startswith("Dockerfile")):
                try:
                    if p.stat().st_size <= MAX_BYTES:
                        yield p
                except OSError:
                    continue


def read_text(p: Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def rel(p: Path, root: Path) -> str:
    try:
        return p.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return p.name


def mask(secret: str) -> str:
    s = secret.strip()
    return (s[:4] + "…" + f"[{len(s)} chars, redacted]") if len(s) > 8 else "[redacted]"


def snippet(line: str, limit: int = 160) -> str:
    from engine.agents.deploy import redact  # the Deploy agent's credential scrubber
    s = redact(line.strip())
    return s if len(s) <= limit else s[:limit] + "…"


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    category: str
    severity: Severity
    pattern: re.Pattern
    globs: tuple[str, ...]
    explanation: str
    confidence: str = "medium"
    exclude_globs: tuple[str, ...] = ()

    def applies(self, path: str) -> bool:
        name = path.rsplit("/", 1)[-1]
        ok = any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(name, g) for g in self.globs)
        return ok and not any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(name, g) for g in self.exclude_globs)


def finding(rule_id: str, name: str, cat: str, severity: Severity, explanation: str, tool: str, *,
            file: str | None = None, line: int | None = None, evidence: str | None = None,
            component: str | None = None, confidence: str = "medium", impact: str | None = None,
            remediation: str | None = None) -> Finding:
    c = category(cat)
    return Finding(rule_id=rule_id, name=name, category=cat, severity=severity, file=file, line=line,
                   component=component, explanation=explanation, impact=impact or c.impact,
                   remediation=remediation or c.remediation, evidence=evidence, tool=tool, confidence=confidence,
                   cwe=c.cwe, owasp=c.owasp)


def regex_scan(root: Path, rules: list[Rule], tool: str) -> list[Finding]:
    out: list[Finding] = []
    for p in iter_files(root):
        r = rel(p, root)
        active = [x for x in rules if x.applies(r)]
        if not active:
            continue
        text = read_text(p)
        if text is None:
            continue
        lines = text.splitlines()
        for rule in active:
            for m in rule.pattern.finditer(text):
                ln = text.count("\n", 0, m.start()) + 1
                out.append(finding(rule.id, rule.name, rule.category, rule.severity, rule.explanation, tool, file=r,
                                   line=ln, evidence=snippet(lines[ln - 1] if ln - 1 < len(lines) else m.group(0)),
                                   confidence=rule.confidence))
    return out

