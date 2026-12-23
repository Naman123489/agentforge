"""Planner output schemas (from ForgeAI ai1-planner, extended for AgentForge).

The model returns {plan, openapi_spec}. Everything here is validated before the orchestrator sees it.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Owner = Literal["backend", "frontend"]
Confidence = Literal["high", "medium", "low"]


class Assumption(BaseModel):
    assumption_id: str  # e.g. ASM-01
    location: str  # e.g. "POST /api/orders requestBody"
    assumed_value: str  # e.g. "customer_id is optional; defaults to authenticated user"
    confidence: Confidence  # high / medium / low
    backend_impact: str  # e.g. "Backend must resolve customer_id from JWT sub claim"
    reviewer_check: str  # e.g. "Contract test asserts 401 when no bearer token"


class Task(BaseModel):
    task_id: str
    title: str
    description: str
    owner: Owner
    endpoints: list[str] = Field(default_factory=list)  # "METHOD /api/path" this task implements (backend) or calls (frontend)
    dependencies: list[str] = Field(default_factory=list)
    acceptance_checks: list[str] = Field(min_length=1)
    files_allowed: list[str] = Field(default_factory=list)


class ProjectPlan(BaseModel):
    project_name: str
    summary: str
    requirements: list[str] = Field(default_factory=list)  # concrete features extracted from the request
    assumptions: list[str] = Field(default_factory=list)
    assumption_register: list[Assumption] = Field(default_factory=list)  # structured ambiguities replacing open_questions
    technology_stack: list[str] = Field(min_length=1)
    tasks: list[Task] = Field(min_length=1)
    risks: list[str] = Field(default_factory=list)


class PlannerOutput(BaseModel):
    plan: ProjectPlan
    openapi_spec: dict[str, Any]


class PlannerArtifacts(BaseModel):
    """What the Planner hands to the orchestrator (all validated)."""

    plan: ProjectPlan
    contract_yaml: str
    types_ts: str
    task_assignments: list[dict]
    parallel_groups: list[list[str]]  # task ids per wave; tasks in one wave have no dependency on each other
    problems: list[str] = Field(default_factory=list)  # empty == valid
    attempts: int = 0
    models_used: list[str] = Field(default_factory=list)
    tokens: int = 0
    cost_usd: float = 0.0
