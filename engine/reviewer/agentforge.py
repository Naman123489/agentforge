"""Run the AI2 Reviewer on an AgentForge workspace.

AI2's generic run_project_checks() expects a backend virtualenv, a frontend test script and npm on PATH. AgentForge
workspaces are built and checked by the engine's own suites (backend_checks, frontend_checks), so this adapter feeds
those executed results, plus AI2's contract checks and an advisory bandit scan, into AI2's verdict(). The verdict is
deterministic: a required check that failed or did not run rejects the stage. No model is involved.

Change: AgentForge Reviewer-Planner collaboration. Contract-related checks are tagged so the pipeline can route
them to the Planner for contract repair instead of rolling back the entire run.
"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import yaml

from engine.agents.backend_checks import run_backend_checks
from engine.agents.contract import Contract
from engine.agents.frontend_checks import run_frontend_checks
from engine.agents.runner import Runner
from engine.schemas import CheckResult as EngineCheck

from .check_runner import run_check
from .checks import run_contract_checks
from .e2e_auth import run_e2e_auth_flow
from .events import EventEmitter
from .explanations import fallback_explanations
from .schemas import InternalCheckResult, RequiredFix
from .verdict import verdict

# AI2 policy names for the checks this adapter adds. Engine suite checks are always required.
AGENTFORGE_POLICY = {"contract": "required", "contract_conformance": "required", "contract_drift": "required",
                     "security": "advisory"}

# Check names that indicate a contract-level problem (OpenAPI spec, types drift, conformance).
CONTRACT_CHECK_NAMES = {"contract", "contract_conformance", "contract_drift"}


def _owner_for_check(name: str) -> str:
    """Map a check name to the agent most likely responsible for fixing it."""
    if name in CONTRACT_CHECK_NAMES:
        return "planner"
    if name.startswith("frontend"):
        return "frontend"
    if name.startswith("backend"):
        return "backend"
    return "shared"


def _is_contract_related(name: str) -> bool:
    """True if a failing check indicates a contract/OpenAPI problem rather than implementation logic."""
    return name in CONTRACT_CHECK_NAMES


def _from_engine(prefix: str, c: EngineCheck) -> InternalCheckResult:
    """An engine check that was skipped (tool missing, backend not importable) did not run: it does not pass."""
    log = c.log if not c.skipped else f"NOT EXECUTED: {c.log}"
    contract_related = prefix in CONTRACT_CHECK_NAMES or f"{prefix}: {c.name}" in CONTRACT_CHECK_NAMES
    agent_owner = _owner_for_check(f"{prefix}: {c.name}")
    return InternalCheckResult(name=f"{prefix}: {c.name}", passed=c.passed and not c.skipped, required=True,
                               duration_s=(c.duration_ms or 0) / 1000,
                               exit_code=c.exit_code if c.exit_code is not None else (0 if c.passed and not c.skipped else 1),
                               log_tail=log[-6000:],
                               contract_related=contract_related,
                               agent_owner=agent_owner)


def collect_checks(root: Path, contract: Contract, runner: Runner, with_frontend: bool,
                   on_check: Callable[[InternalCheckResult], None] | None = None,
                   assumption_register: list[dict] | None = None) -> list[InternalCheckResult]:
    results: list[InternalCheckResult] = []

    def add(r: InternalCheckResult) -> None:
        results.append(r)
        if on_check:
            on_check(r)

    for r in run_contract_checks(root, AGENTFORGE_POLICY):
        r.contract_related = True
        r.agent_owner = "planner"
        add(r)
    for c in run_backend_checks(root, contract, runner):
        add(_from_engine("backend", c))
    if with_frontend:  # both sides exist now, so serving the UI with the backend is required
        for c in run_frontend_checks(root, contract, runner, require_integration=True):
            add(_from_engine("frontend", c))
    if (root / "backend").is_dir():
        # Application code only: generated tests (backend/test_*.py) build SQL for fixtures and would be flagged.
        sources = [p.relative_to(root).as_posix() for p in sorted((root / "backend").rglob("*.py"))
                   if not p.name.startswith("test_") and "tests" not in p.parts and ".venv" not in p.parts]
        if not sources:
            pass
        elif shutil.which("bandit") or _has_module("bandit"):
            add(run_check("security", [sys.executable, "-m", "bandit", "-q", "-ll", *sources], root, timeout=120, required=False))
        else:
            add(InternalCheckResult(name="security", passed=False, required=False, log_tail="NOT EXECUTED: bandit is not installed.",
                                   agent_owner="shared"))

    # ---- integration_e2e: E2E auth token-flow verification (Change A) ----
    # Primary gate: register -> login -> protected(with token) ->
    # protected(without token) against the live generated backend.
    contract_path = root / "contract" / "openapi.yaml"
    if contract_path.is_file():
        try:
            spec = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            spec = None
    else:
        spec = None

    if spec:
        e2e_passed, e2e_msg = run_e2e_auth_flow(root, spec)
        add(InternalCheckResult(
            name="integration_e2e",
            passed=e2e_passed,
            required=True,
            duration_s=0.0,
            exit_code=0 if e2e_passed else 1,
            log_tail=e2e_msg,
            agent_owner="backend",
        ))
    else:
        add(InternalCheckResult(
            name="integration_e2e",
            passed=False,
            required=True,
            duration_s=0.0,
            exit_code=1,
            log_tail="integration_e2e: Cannot run E2E auth flow: contract/openapi.yaml is missing or invalid.",
            agent_owner="backend",
        ))

    return results


def contract_failing_checks(results: list[InternalCheckResult]) -> list[InternalCheckResult]:
    """Return required checks that failed and are contract-related (candidates for Planner repair)."""
    return [r for r in results if r.required and not r.passed and r.contract_related]


def non_contract_failing_checks(results: list[InternalCheckResult]) -> list[InternalCheckResult]:
    """Return required checks that failed and are NOT contract-related (implementation logic issues)."""
    return [r for r in results if r.required and not r.passed and not r.contract_related]


def _has_module(name: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(name) is not None


def policy_for(results: list[InternalCheckResult]) -> dict[str, str]:
    return {r.name: "required" if r.required else "advisory" for r in results}


def public_check(r: InternalCheckResult) -> dict:
    """Platform CheckResult, plus the dashboard's `skipped` and `required` extensions."""
    return {"name": r.name, "passed": r.passed, "exit_code": r.exit_code, "duration_ms": max(0, round(r.duration_s * 1000)),
            "log": r.log_tail, "skipped": r.log_tail.startswith("NOT EXECUTED"), "required": r.required}


def fix_text(f: RequiredFix) -> str:
    where = f" ({f.file})" if f.file else ""
    return f"[{f.owner}]{where} {f.problem.rstrip('.')}. Suggested action: {f.suggestion}"


def review(root: Path, contract: Contract, runner: Runner, stage_id: str, attempt: int, with_frontend: bool,
           emitter: EventEmitter | None = None,
           assumption_register: list[dict] | None = None,
           contract_repair_loops: int = 0) -> dict:
    """Execute every check and decide. Returns the platform ReviewReport (plus `summary`).

    Change: AgentForge Reviewer-Planner collaboration. Accepts `assumption_register` (structured assumptions from
    the Planner) and `contract_repair_loops` (count of Reviewer->Planner repair iterations already used).
    """
    if emitter:
        emitter.emit("review.started", stage_id=stage_id, attempt=attempt)
    on_check = (lambda r: emitter.emit("check.result", stage_id=stage_id, name=r.name, passed=r.passed,
                                       required=r.required, duration_s=r.duration_s)) if emitter else None
    results = collect_checks(root, contract, runner, with_frontend, on_check,
                             assumption_register=assumption_register)
    decision = verdict(results, policy_for(results))
    failing_required = [r for r in results if r.required and not r.passed]
    fixes = fallback_explanations(failing_required) if decision != "approve" else []
    advisory_failed = [r.name for r in results if not r.required and not r.passed]
    summary = ("All required checks passed." if decision == "approve"
               else f"Review rejected: {len(failing_required)} required check(s) failed.")
    if advisory_failed:
        summary += f" Advisory findings: {', '.join(advisory_failed)}."
    report = {"stage_id": stage_id, "verdict": decision, "checks": [public_check(r) for r in results],
              "required_fixes": [fix_text(f) for f in fixes], "summary": summary,
              "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
              "contract_repair_loops": contract_repair_loops}
    if emitter:
        emitter.emit("review.verdict", stage_id=stage_id, attempt=attempt, verdict=decision, summary=summary,
                     required_fixes=report["required_fixes"])
    return report
