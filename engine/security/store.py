"""Security reports on disk, next to the run (data/runs/<run>/security.json). Writes are atomic."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .models import SecurityReport


def report_path(run_dir: Path) -> Path:
    return Path(run_dir) / "security.json"


def save_report(run_dir: Path, report: SecurityReport) -> None:
    p = report_path(run_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(report.model_dump_json(indent=1), encoding="utf-8")
    os.replace(tmp, p)


def load_report(run_dir: Path) -> SecurityReport | None:
    p = report_path(run_dir)
    if not p.is_file():
        return None
    try:
        return SecurityReport.model_validate(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
