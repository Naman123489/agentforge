"""Dependency and supply-chain audit.

Offline checks (always): lockfiles, pinning, install scripts, typosquat names.
Online CVE lookup (only when the policy allows network): OSV.dev batch query with exact versions from lockfiles and
pinned requirements. Only package names and versions are sent. When the network is not allowed the CVE audit is
reported as NOT executed, never as clean.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from ..models import Finding, ToolRun
from ..models import Severity as S
from .base import finding, rel

OSV_URL = "https://api.osv.dev/v1/querybatch"
POPULAR = {
    "npm": ["react", "react-dom", "express", "lodash", "axios", "vite", "typescript", "next", "vue", "webpack",
            "chalk", "commander", "dotenv", "moment", "request", "jsonwebtoken", "bcrypt", "mongoose", "cors",
            "body-parser", "nodemon", "eslint", "prettier", "jest", "tailwindcss", "zod", "uuid", "debug"],
    "pypi": ["requests", "fastapi", "flask", "django", "numpy", "pandas", "pydantic", "uvicorn", "httpx", "sqlalchemy",
             "boto3", "pytest", "setuptools", "urllib3", "cryptography", "jinja2", "pyyaml", "openai", "colorama",
             "python-dateutil", "beautifulsoup4", "pillow", "psycopg2", "bcrypt"],
}
SCRIPT_HOOKS = ("preinstall", "install", "postinstall", "prepare")
REMOTE_EXEC = re.compile(r"(curl|wget|Invoke-WebRequest|iwr|https?://|node\s+-e|eval|base64)", re.IGNORECASE)
REQ_LINE = re.compile(r"^\s*([A-Za-z0-9_.\-\[\]]+)\s*(==|>=|<=|~=|>|<|!=)?\s*([^;#\s]*)")


def _lev1(a: str, b: str) -> bool:
    """Edit distance exactly 1 (or one transposition)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]]
                                  and a[diff[1]] == b[diff[0]])
    s, t = (a, b) if len(a) < len(b) else (b, a)
    return any(t[:i] + t[i + 1:] == s for i in range(len(t)))


def _typosquat(name: str, eco: str) -> str | None:
    n = name.lower()
    return next((p for p in POPULAR[eco] if n != p and _lev1(n, p)), None)


def _manifests(root: Path) -> list[Path]:
    out = []
    for pattern in ("package.json", "requirements*.txt", "pyproject.toml"):
        for p in root.rglob(pattern):
            if not any(x in p.parts for x in ("node_modules", ".venv", "venv", ".git", "dist", "site-packages")):
                out.append(p)
    return sorted(out)


def offline(root: Path) -> tuple[list[Finding], list[tuple[str, str, str]]]:
    """Findings plus the exact (ecosystem, name, version) list for the CVE lookup."""
    out: list[Finding] = []
    pinned: list[tuple[str, str, str]] = []
    for m in _manifests(root):
        r = rel(m, root)
        if m.name == "package.json":
            try:
                pkg = json.loads(m.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            lock = m.parent / "package-lock.json"
            if deps and not (lock.exists() or (m.parent / "pnpm-lock.yaml").exists() or (m.parent / "yarn.lock").exists()):
                out.append(finding("DEP-NO-LOCK", "No lockfile for npm dependencies", "supply_chain", S.MEDIUM,
                                   f"{r} has dependencies but no lockfile; every install can resolve different code.",
                                   "dependency_audit", file=r))
            for name, ver in deps.items():
                if (t := _typosquat(name, "npm")):
                    out.append(finding("DEP-TYPO", f"Possible typosquat: {name}", "supply_chain", S.HIGH,
                                       f"{name!r} is one edit away from the popular package {t!r}.", "dependency_audit",
                                       file=r, evidence=f"{name}: {ver}", confidence="medium"))
                if isinstance(ver, str) and ver.startswith(("http:", "git+http:")):
                    out.append(finding("DEP-INSECURE-SRC", f"{name} installed over plain HTTP", "supply_chain", S.HIGH,
                                       "The package source can be replaced in transit.", "dependency_audit", file=r,
                                       evidence=f"{name}: {ver}"))
            for hook in SCRIPT_HOOKS:
                cmd = pkg.get("scripts", {}).get(hook)
                if cmd:
                    bad = REMOTE_EXEC.search(cmd)
                    out.append(finding("DEP-INSTALL-SCRIPT", f"npm {hook} script", "malware" if bad else "supply_chain",
                                       S.HIGH if bad else S.LOW,
                                       f"`{hook}` runs automatically on install" + (" and downloads or evaluates code."
                                                                                   if bad else "."),
                                       "dependency_audit", file=r, evidence=f"{hook}: {cmd[:120]}",
                                       confidence="high" if bad else "low"))
            if lock.exists():
                try:
                    data = json.loads(lock.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
                scripted = []
                for path, info in (data.get("packages") or {}).items():
                    if not path.startswith("node_modules/") or not isinstance(info, dict):
                        continue
                    name = path.rsplit("node_modules/", 1)[-1]
                    if info.get("version"):
                        pinned.append(("npm", name, info["version"]))
                    if info.get("hasInstallScript"):
                        scripted.append(name)
                if scripted:
                    out.append(finding("DEP-LOCK-SCRIPTS", f"{len(scripted)} installed package(s) run install scripts",
                                       "supply_chain", S.INFO, "These packages execute code during npm install: "
                                       + ", ".join(sorted(scripted)[:15]), "dependency_audit", file=rel(lock, root),
                                       confidence="low"))
        elif m.name.startswith("requirements"):
            for i, line in enumerate(m.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if not line.strip() or line.strip().startswith(("#", "-")):
                    continue
                mm = REQ_LINE.match(line)
                if not mm:
                    continue
                name, op, ver = mm.group(1).split("[")[0], mm.group(2), mm.group(3)
                if (t := _typosquat(name, "pypi")):
                    out.append(finding("DEP-TYPO", f"Possible typosquat: {name}", "supply_chain", S.HIGH,
                                       f"{name!r} is one edit away from the popular package {t!r}.", "dependency_audit",
                                       file=r, line=i, evidence=line.strip()[:120]))
                if op == "==" and ver:
                    pinned.append(("PyPI", name, ver))
                else:
                    out.append(finding("DEP-UNPINNED", f"Unpinned Python dependency {name}", "supply_chain", S.LOW,
                                       "Without an exact version the build installs whatever is newest.",
                                       "dependency_audit", file=r, line=i, evidence=line.strip()[:120], confidence="low"))
    return out, pinned


def osv(pinned: list[tuple[str, str, str]], timeout: float = 20.0) -> tuple[list[Finding], str | None]:
    """CVE lookup. Returns (findings, error)."""
    import httpx
    if not pinned:
        return [], None
    pinned = sorted(set(pinned))[:1000]
    queries = [{"package": {"ecosystem": e, "name": n}, "version": v} for e, n, v in pinned]
    try:
        r = httpx.post(OSV_URL, json={"queries": queries}, timeout=timeout)
        r.raise_for_status()
        results = r.json().get("results", [])
    except (httpx.HTTPError, ValueError) as e:
        return [], f"OSV query failed: {type(e).__name__}"
    out = []
    for (eco, name, ver), res in zip(pinned, results):
        for v in (res or {}).get("vulns", [])[:5]:
            vid = v.get("id", "?")
            sev = S.HIGH if vid.startswith(("GHSA", "CVE", "PYSEC")) else S.MEDIUM
            out.append(finding(f"DEP-CVE-{vid}", f"{name} {ver}: {vid}", "dependency_cve", sev,
                               f"{eco} package {name}@{ver} is affected by {vid} (OSV.dev). Severity defaults to high "
                               "until the advisory's score is reviewed.", "osv_cve_lookup", component=f"{name}@{ver}",
                               evidence=f"https://osv.dev/vulnerability/{vid}", confidence="high"))
    return out, None


def scan(root: Path, network: bool) -> tuple[list[Finding], list[ToolRun]]:
    t0 = time.monotonic()
    found, pinned = offline(root)
    runs = [ToolRun(tool="dependency_audit", executed=True, findings=len(found),
                    duration_ms=int((time.monotonic() - t0) * 1000))]
    if not network:
        runs.append(ToolRun(tool="osv_cve_lookup", executed=False,
                            note="network not allowed by the security policy (offline-first for this project)"))
        return found, runs
    t1 = time.monotonic()
    cves, err = osv(pinned)
    runs.append(ToolRun(tool="osv_cve_lookup", executed=err is None, findings=len(cves),
                        duration_ms=int((time.monotonic() - t1) * 1000),
                        note=err or f"{len(set(pinned))} pinned packages checked"))
    return found + cves, runs
