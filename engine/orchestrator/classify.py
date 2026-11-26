"""Request classification and decomposition (deterministic first; a cheap model only breaks ties).

Not every request is an app build. Categories map to the agents and tools that handle them:
    app_build          Planner -> Backend || Frontend -> Reviewer -> Security (the existing pipeline)
    security_audit     Security agent on an existing project/run
    database           DB agent: recommend, design schema + migrations, inspect/verify a connection
    research, writing, document, data_analysis, visualization, file_processing, planning, automation,
    api_integration, browser_automation, productivity
                       general agent with task tools (files, data analysis, charts, guarded web fetch, approved MCP)
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

Category = Literal["app_build", "security_audit", "database", "research", "writing", "document", "data_analysis",
                   "visualization", "file_processing", "planning", "automation", "api_integration",
                   "browser_automation", "productivity"]

RULES: list[tuple[str, list[str]]] = [
    ("security_audit", [r"\bsecurity (audit|review|scan)\b", r"\bvulnerab", r"\bpen ?test", r"\bthreat model",
                        r"\bscan (the|my|this) (project|app|code|repo)", r"\bcve\b", r"\bowasp\b"]),
    ("database", [r"\bdatabase\b", r"\bsupabase\b", r"\bschema\b", r"\bmigrations?\b", r"\brls\b", r"\bpostgres",
                  r"\bsql\b", r"\btables?\b.*\b(design|create)", r"\bwhich (db|database)\b"]),
    ("app_build", [r"\b(build|create|make|generate)\b.{0,40}\b(app|application|website|web app|saas|dashboard|"
                   r"portal|platform|store|game|tool for)\b", r"\b(crud|full[- ]stack|frontend and backend)\b",
                   r"\busers (sign up|log in|login)\b"]),
    ("data_analysis", [r"\banaly[sz]e\b.*\b(data|csv|spreadsheet|sales|numbers|dataset|xlsx|json)\b", r"\bcsv\b",
                       r"\bspreadsheet\b", r"\b(average|median|trend|correlat|group by|pivot|statistics)\b"]),
    ("visualization", [r"\b(chart|graph|plot|visuali[sz]|histogram|bar chart|line chart)\b"]),
    ("research", [r"\bresearch\b", r"\bfind (out|information|sources)\b", r"\bcompare\b.*\b(options|tools|vendors|"
                  r"frameworks|libraries)\b", r"\bwhat is the (best|latest)\b", r"\blook up\b", r"\bsummari[sz]e\b.*"
                  r"\b(article|page|url|paper|website)\b", r"https?://"]),
    ("document", [r"\b(report|memo|proposal|spec|specification|documentation|readme|guide|sop|policy)\b"]),
    ("writing", [r"\b(write|draft|rewrite|edit|proofread)\b.*\b(email|post|blog|essay|letter|copy|story|tweet|"
                 r"announcement|bio)\b"]),
    ("file_processing", [r"\b(convert|merge|split|rename|extract|clean|dedupe|deduplicate|parse)\b.*\b(file|files|csv|"
                         r"json|text|log|logs)\b"]),
    ("planning", [r"\b(plan|roadmap|schedule|timeline|itinerary|milestones?|breakdown|okrs?)\b"]),
    ("automation", [r"\bautomat", r"\bworkflow\b", r"\bn8n\b", r"\bcron\b", r"\bevery (day|week|hour|morning)\b"]),
    ("api_integration", [r"\b(api|webhook|endpoint|integrat)\w*\b.*\b(call|connect|integrat|sync|fetch)\w*\b",
                         r"\bgithub\b", r"\bslack\b", r"\bfigma\b"]),
    ("browser_automation", [r"\b(browser|playwright|scrape|screenshot|click|fill (in|out) the form|navigate to)\b"]),
    ("productivity", [r"\b(todo|to-do|checklist|meeting notes|agenda|summary of my|organi[sz]e)\b"]),
]

AGENTS = {
    "app_build": ["planner", "backend", "frontend", "reviewer", "security"],
    "security_audit": ["security"],
    "database": ["database"],
}
TOOLS = {
    "app_build": ["build_pipeline"],
    "data_analysis": ["read_file", "analyze_data", "write_file"],
    "visualization": ["analyze_data", "create_chart", "write_file"],
    "research": ["web_fetch", "write_file"],
    "document": ["read_file", "write_file"],
    "writing": ["write_file"],
    "file_processing": ["list_files", "read_file", "write_file", "analyze_data"],
    "planning": ["write_file"],
    "automation": ["write_file", "mcp"],
    "api_integration": ["web_fetch", "mcp", "write_file"],
    "browser_automation": ["mcp"],
    "productivity": ["write_file"],
    "database": ["db_recommend", "db_design"],
    "security_audit": ["security_scan"],
}
NETWORK = {"research", "api_integration", "browser_automation"}


class Step(BaseModel):
    id: str
    category: Category
    goal: str
    agents: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)


class Classification(BaseModel):
    primary: Category
    categories: list[Category]
    complexity: Literal["simple", "moderate", "complex"]
    confidence: float
    needs_network: bool
    reason: str
    steps: list[Step]


def _hits(text: str) -> dict[str, int]:
    return {cat: sum(1 for rx in pats if re.search(rx, text, re.IGNORECASE | re.DOTALL)) for cat, pats in RULES}


def classify(prompt: str, has_files: bool = False, run_id: str | None = None) -> Classification:
    text = " ".join(prompt.split())
    hits = _hits(text)
    if has_files:
        hits["file_processing"] += 1
        if re.search(r"\.(csv|xlsx|json|tsv)\b", text, re.IGNORECASE) or hits["data_analysis"]:
            hits["data_analysis"] += 1
    if run_id and hits["security_audit"]:
        hits["security_audit"] += 2
    ranked = [c for c, n in sorted(hits.items(), key=lambda kv: -kv[1]) if n > 0]
    if not ranked:
        ranked = ["writing" if len(text) < 200 else "document"]
    primary = ranked[0]
    # An app build absorbs DB/visualisation/planning/document words ("a dashboard with charts" is still an app).
    if primary == "app_build" or (hits["app_build"] and hits["app_build"] >= hits[primary]):
        primary = "app_build"
        ranked = ["app_build"] + [c for c in ranked if c == "security_audit"]
    total = sum(hits.values()) or 1
    confidence = round(hits.get(primary, 0) / total, 2) if hits.get(primary) else 0.3
    words = len(text.split())
    complexity = "complex" if (primary == "app_build" or words > 120 or len(ranked) > 2) else (
        "moderate" if words > 30 or len(ranked) > 1 else "simple")
    steps: list[Step] = []
    cats = ranked[:3]
    for i, cat in enumerate(cats):
        deps = []
        if cat == "security_audit" and "app_build" in cats[:i]:
            deps = [steps[cats.index("app_build")].id]
        elif cat == "visualization" and "data_analysis" in cats[:i]:
            deps = [steps[cats.index("data_analysis")].id]
        steps.append(Step(id=f"S{i + 1}", category=cat, goal=text if i == 0 else f"{cat.replace('_', ' ')} for: {text}",
                          agents=AGENTS.get(cat, ["general"]), tools=TOOLS.get(cat, ["write_file"]), depends_on=deps))
    # general-agent categories are handled by ONE general step (one agent, all their tools) unless something depends
    general = [s for s in steps if s.agents == ["general"]]
    if len(general) > 1:
        merged = Step(id=general[0].id, category=general[0].category, goal=text, agents=["general"],
                      tools=sorted({t for s in general for t in s.tools}), depends_on=general[0].depends_on)
        steps = [s for s in steps if s.agents != ["general"]] + [merged]
    return Classification(primary=primary, categories=cats, complexity=complexity, confidence=confidence,  # type: ignore[arg-type]
                          needs_network=any(c in NETWORK for c in cats), steps=steps,
                          reason="matched: " + ", ".join(f"{c} ({hits[c]})" for c in cats if hits.get(c)) or "default")
