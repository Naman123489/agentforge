"""Scan any project folder with the Security agent and write a JSON + Markdown report.

    .venv/Scripts/python scripts/security_scan.py <project> [--network] [--no-dynamic] [--out DIR] [--previous report.json]

--network      allow the online CVE lookup (OSV.dev; only package names and versions are sent). Web projects use it by
               default; non-web projects are offline unless this flag is given.
--no-dynamic   skip the loopback probes of backend/app.py.
--previous     merge with an earlier report: findings that disappeared are marked verified_fixed.
Exit code: 0 = release gate allows, 2 = unresolved critical findings.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.security import SecurityAgent, SecurityReport, release_gate


def markdown(rep: SecurityReport) -> str:
    gate = release_gate(rep)
    lines = [f"# Security report: {rep.target}", "", f"- Project kind: {rep.project_kind}; policy: {rep.policy['name']}",
             f"- Release gate: {'ALLOWED' if gate.allowed else 'BLOCKED'} ({gate.reason})", f"- {rep.summary()}", "",
             "## Tools", "", "| Tool | Executed | Findings | Note |", "|---|---|---|---|"]
    lines += [f"| {t.tool} | {'yes' if t.executed else 'NO'} | {t.findings} | {t.note} |" for t in rep.tools]
    lines += ["", "## Findings", ""]
    for f in sorted(rep.findings, key=lambda x: (x.severity.rank, x.file or "")):
        where = f"{f.file}:{f.line}" if f.file and f.line else (f.file or f.component or "-")
        lines += [f"### [{f.severity.value.upper()}] {f.name} ({f.verification_status})", "",
                  f"- Where: `{where}`  - Category: {f.category} ({f.cwe}, {f.owasp})  - Tool: {f.tool}",
                  f"- Explanation: {f.explanation}", f"- Impact: {f.impact}", f"- Remediation: {f.remediation}"]
        if f.evidence:
            lines.append(f"- Evidence (redacted): `{f.evidence}`")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--network", action="store_true")
    ap.add_argument("--no-dynamic", action="store_true")
    ap.add_argument("--out", default=None)
    ap.add_argument("--previous", default=None)
    a = ap.parse_args()
    root = Path(a.project).resolve()
    prev = SecurityReport.model_validate_json(Path(a.previous).read_text(encoding="utf-8")) if a.previous else None
    rep = SecurityAgent(on_progress=lambda p, m: print(f"  {m}", file=sys.stderr)).scan(
        root, network_authorized=a.network, dynamic_probe=False if a.no_dynamic else None, previous=prev)
    out = Path(a.out or root / ".agentforge" / "security")
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(rep.model_dump_json(indent=1), encoding="utf-8")
    (out / "report.md").write_text(markdown(rep), encoding="utf-8")
    c = rep.counts()
    print(json.dumps({"counts": c, "gate": release_gate(rep).model_dump(), "report": str(out / "report.md")}, indent=1))
    return 0 if release_gate(rep).allowed else 2


if __name__ == "__main__":
    raise SystemExit(main())
