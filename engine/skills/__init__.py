"""Model-independent skills: markdown instructions (skills/<name>/SKILL.md) injected into the agent's prompt.

A skill is plain text, so it works the same with any model. Selection: the user's explicit choice, otherwise
skills whose `triggers` match words in the goal (at most 3). For small context windows only the "Core rules"
section is included.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parents[2] / "skills"


@dataclass
class Skill:
    name: str
    description: str
    triggers: list[str]
    core: str
    full: str

    def public(self) -> dict:
        return {"name": self.name, "description": self.description, "triggers": self.triggers}


def parse_skill(text: str) -> Skill:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
    if not m:
        raise ValueError("SKILL.md needs a front-matter block")
    meta = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    meta = {k.strip(): v.strip() for k, v in meta.items()}
    body = m.group(2).strip()
    core = re.search(r"## Core rules\n(.*?)(\n## |\Z)", body, re.DOTALL)
    return Skill(name=meta["name"], description=meta.get("description", ""),
                 triggers=[t.strip().lower() for t in meta.get("triggers", "").split(",") if t.strip()],
                 core=(core.group(1).strip() if core else body[:600]), full=body)


class SkillLoader:
    def __init__(self, root: Path = DEFAULT_DIR):
        self.root = root
        self.skills: dict[str, Skill] = {}
        self.last_selected: list[str] = []
        for f in sorted(root.glob("*/SKILL.md")) if root.exists() else []:
            try:
                s = parse_skill(f.read_text(encoding="utf-8"))
                self.skills[s.name] = s
            except (ValueError, KeyError, OSError):
                continue

    def list(self) -> list[dict]:
        return [s.public() for s in self.skills.values()]

    def select(self, requested: list[str] | None, goal: str, limit: int = 3) -> list[str]:
        if requested:
            unknown = [n for n in requested if n not in self.skills]
            if unknown:
                raise ValueError(f"unknown skill(s): {unknown}")
            return list(dict.fromkeys(requested))
        words = goal.lower()
        scored = []
        for s in self.skills.values():
            hits = sum(1 for t in s.triggers if re.search(rf"(?<![a-z]){re.escape(t)}(?![a-z])", words))
            if hits:
                scored.append((hits, s.name))
        return [n for _, n in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]

    def render(self, requested: list[str] | None, goal: str, context_window: int | None) -> str:
        names = self.select(requested, goal)
        self.last_selected = names
        small = (context_window or 8192) < 16384
        parts = []
        for n in names:
            s = self.skills[n]
            parts.append(f"[{s.name}] " + (s.core if small else s.full))
        return "\n\n".join(parts)
