"""Planner / Architect: request -> validated ProjectPlan + OpenAPI 3.1 contract + types.ts + task assignments.

Merges ForgeAI ai1-planner (plan schema, validation, TypeScript, assignments) with AgentForge's contract rules
(server/planner.py), and calls models only through the shared ModelRouter (role "planner", slot A by policy).
Invalid output is re-asked with the exact validator findings; nothing unvalidated reaches the orchestrator.

Change A (Two-Pass Contract Generation): plan() first attempts a draft -> refine two-pass flow. Pass 1 (draft)
produces a preliminary contract + plan, flagging ambiguities as plan.open_questions. Pass 2 (refine) resolves as
many questions as possible and emits the final validated contract. If two-pass fails at any point, the pipeline
falls back to the original single-pass behaviour so nothing upstream is disturbed.
"""

from __future__ import annotations

from engine.prompts import compose

import json
import re
from typing import Any

import yaml
from pydantic import ValidationError

from engine.router import ModelRouter, Slot

from .artifacts import create_task_assignments, schema_to_typescript
from .schemas import PlannerArtifacts, PlannerOutput
from .validate import contract_problems_for, normalize_output, parallel_groups, plan_problems

STACK = ["FastAPI", "SQLite", "React", "TypeScript", "Vite"]

# Versioned modular prompt (engine/prompts); v1 is the original text. SYSTEM stays for
# backward compatibility; agents compose the active version per call.
SYSTEM = compose("planner", "v1").text

# Two-pass prompt modules (planner.draft_v1 / planner.refine_v1 in engine/prompts/roles.toml).
DRAFT_SYSTEM = compose("planner", "draft_v1").text
REFINE_SYSTEM = compose("planner", "refine_v1").text

_THINK = re.compile(r"<think>.*?</think>", re.S)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.S)


def parse_output(content: str) -> tuple[PlannerOutput | None, list[str]]:
    text = _FENCE.sub("", _THINK.sub("", content).strip()).strip()
    start = text.find("{")
    if start < 0:
        return None, ["reply contained no JSON object"]
    try:  # decode the first complete object; text after it (a second object, a note) is ignored
        data, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError as e:
        try:  # the two mistakes models make most: trailing commas and // or /* */ comments (run_aee2414d7dc9)
            data, _ = json.JSONDecoder().raw_decode(lenient_json(text[start:]))
        except json.JSONDecodeError:
            near = text[start:][max(0, e.pos - 80):e.pos + 40].replace("\n", " ")
            return None, [f"invalid JSON at line {e.lineno} col {e.colno}: {e.msg}. Near: ...{near}... "
                          "(no trailing commas, no comments, double-quoted keys)"[:400]]
    try:
        return PlannerOutput.model_validate(data), []
    except ValidationError as e:
        return None, [f"{'.'.join(map(str, er['loc']))}: {er['msg']}" for er in e.errors()[:12]]


def lenient_json(text: str) -> str:
    """Remove // and /* */ comments and trailing commas outside strings, and turn 'single-quoted' strings into
    "double-quoted" ones (a ' outside a string is never valid JSON). Nothing else is changed."""
    out: list[str] = []
    i, n, in_str = 0, len(text), False
    while i < n:
        ch = text[i]
        if not in_str and ch == "'":  # 'Mark complete updates progress' -> "Mark complete updates progress"
            j, buf = i + 1, []
            while j < n and text[j] != "'":
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j + 1] if text[j + 1] == "'" else text[j:j + 2])
                    j += 2
                    continue
                buf.append('\\"' if text[j] == '"' else text[j])
                j += 1
            out.append('"' + "".join(buf) + '"')
            i = j + 1
            continue
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        elif ch in "}]":
            j = len(out) - 1
            while j >= 0 and out[j] in " \t\r\n":
                j -= 1
            if j >= 0 and out[j] == ",":
                del out[j]
            out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def check_output(out: PlannerOutput) -> list[str]:
    return contract_problems_for(out.openapi_spec) + plan_problems(out.plan, out.openapi_spec)


# ---- Change 4.3: Contract Modularization -------------------------------------

def _group_paths_by_resource(paths: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Group OpenAPI path items by their resource segment (first segment after /api/).

    Example: /api/scores and /api/scores/{id} both group under "scores".
    Paths not under /api/ group under "root".
    """
    groups: dict[str, dict[str, Any]] = {}
    for path, item in paths.items():
        if not isinstance(path, str) or not path.startswith("/api/"):
            resource = "root"
        else:
            rest = path[len("/api/"):]
            resource = rest.split("/")[0] if rest else "root"
        groups.setdefault(resource, {})[path] = item
    return groups


def split_contract_into_modules(spec: dict[str, Any]) -> dict[str, str]:
    """Split an OpenAPI 3.1 spec into modular YAML documents.

    Returns a dict mapping relative module path to YAML text. The merged root
    (contract/openapi.yaml) is NOT included here; callers write it separately
    from contract_yaml so it remains the single canonical artifact consumed by
    the Backend and Frontend agents.

    Modules:
      - contract/security.yaml   components.securitySchemes + root security
      - contract/schemas.yaml    components.schemas
      - contract/paths/<resource>.yaml   one file per API resource group
    """
    modules: dict[str, str] = {}
    components = spec.get("components") or {}

    # security.yaml
    security_schemes = components.get("securitySchemes")
    root_security = spec.get("security")
    if security_schemes or root_security:
        security_doc: dict[str, Any] = {}
        if security_schemes:
            security_doc["components"] = {"securitySchemes": security_schemes}
        if root_security:
            security_doc["security"] = root_security
        modules["contract/security.yaml"] = yaml.safe_dump(
            security_doc, sort_keys=False, allow_unicode=True)

    # schemas.yaml
    schemas = components.get("schemas")
    if schemas:
        modules["contract/schemas.yaml"] = yaml.safe_dump(
            {"components": {"schemas": schemas}}, sort_keys=False, allow_unicode=True)

    # paths/ — one file per resource
    paths = spec.get("paths") or {}
    for resource, path_items in _group_paths_by_resource(paths).items():
        path_doc: dict[str, Any] = {
            "openapi": spec.get("openapi", "3.1.0"),
            "info": spec.get("info", {}),
            "paths": path_items,
        }
        modules[f"contract/paths/{resource}.yaml"] = yaml.safe_dump(
            path_doc, sort_keys=False, allow_unicode=True)

    return modules


# -----------------------------------------------------------------------------


def lint_request(request: str) -> list[str]:
    """Deterministic pre-flight check for underspecified prompts (Change 4.7).

    Runs before any model call to catch prompts that cannot produce a useful
    contract. Returns a list of problem descriptions, or an empty list if the
    request passes. Problems are surfaced to the user as a clarification
    request instead of consuming model tokens to guess.

    This is a minimal safety net for truly broken prompts only — it does not
    attempt to validate semantic completeness, since the model can resolve
    ambiguity through the assumption register.
    """
    problems: list[str] = []

    # 1. Empty or whitespace-only request
    if not request or not request.strip():
        problems.append("Request is empty; please describe the app you want to build.")
        return problems

    text = request.strip()

    # 2. Too short to derive any API surface (single character or two is not enough)
    if len(text) < 3:
        problems.append(
            f"Request too short ({len(text)} chars); please describe the app you want to build."
        )
        return problems

    return problems


def _build_artifacts(out: PlannerOutput, models: list[str], tokens: int, cost: float, attempt: int,
                     problems: list[str] | None = None) -> PlannerArtifacts:
    """Shared artifact assembly used by both single-pass and two-pass paths."""
    if problems is None:
        problems = []
    out.plan.technology_stack = out.plan.technology_stack or STACK
    try:
        groups = parallel_groups(out.plan)
    except ValueError:
        groups = []
    return PlannerArtifacts(
        plan=out.plan,
        contract_yaml=yaml.safe_dump(out.openapi_spec, sort_keys=False, allow_unicode=True),
        types_ts=schema_to_typescript(out.openapi_spec),
        task_assignments=create_task_assignments(out.plan),
        parallel_groups=groups,
        problems=problems,
        attempts=attempt,
        models_used=sorted(set(models)),
        tokens=tokens,
        cost_usd=round(cost, 6),
    )


class PlannerAgent:
    def __init__(self, router: ModelRouter, max_attempts: int = 6):
        self.router = router
        self.max_attempts = max_attempts
        self.fixes: list[str] = []  # deterministic contract repairs applied to the last reply
        self.two_pass_used: bool = False  # True when the two-pass flow produced the result

    async def plan(self, request: str, stage_id: str, existing_contract: str | None = None) -> PlannerArtifacts:
        """Entry point unchanged for the orchestrator.

        Runs pre-flight contract linting (Change 4.7) before any model call to catch underspecified
        prompts without spending tokens. Tries two-pass contract generation first. If the two-pass
        flow fails at any stage, falls back to the original single-pass behaviour so the pipeline
        is never disturbed.
        """
        # Pre-flight contract linting: reject underspecified prompts before spending model tokens.
        lint_problems = lint_request(request)
        if lint_problems:
            raise PlannerFailed(lint_problems, 0)

        try:
            self.two_pass_used = True
            return await self._plan_two_pass(request, stage_id, existing_contract)
        except PlannerFailed:
            self.two_pass_used = False
            return await self._plan_single_pass(request, stage_id, existing_contract)

    # ------------------------------------------------------------------ pass 1: draft
    async def _plan_two_pass(self, request: str, stage_id: str,
                             existing_contract: str | None = None) -> PlannerArtifacts:
        """Draft -> refine. Pass 1 flags ambiguities as assumption_register; pass 2 resolves them and validates.

        If the draft already passes full validation, the refine pass is skipped entirely (single model call).
        """
        user = f"User request:\n{request}"
        if existing_contract:
            user += ("\n\nThis is a FOLLOW-UP. Current contract (keep its endpoints unless the request changes "
                     "them):\n" + existing_contract)
        user += ("\n\nThis is the DRAFT pass. Produce a preliminary contract and plan. Flag every ambiguity or "
                 "missing detail in plan.assumption_register as structured assumptions (id, location, assumed value, "
                 "confidence, backend impact, reviewer check). Do not try to resolve them yet. "
                 "Reply with ONE JSON object only.")

        draft_messages = [
            {"role": "system", "content": DRAFT_SYSTEM},
            {"role": "user", "content": user},
        ]

        draft_out: PlannerOutput | None = None
        draft_problems: list[str] = []
        draft_models: list[str] = []
        draft_tokens, draft_cost = 0, 0.0
        draft_attempts = 0
        for draft_attempts in range(1, self.max_attempts + 1):
            # Downselected to Slot B (Nemotron-3-Super) for routine contract drafting.
            # Router escalates to Slot A (Ultra) on repeated validation failures via
            # escalate_to_premium_after_failures (default 2 attempts).
            res = await self.router.call("planner", draft_messages, task_type="plan",
                                         failed_attempts=draft_attempts - 1, stage_id=stage_id,
                                         preferred_slot=Slot.B)
            draft_models.append(res.model_id)
            draft_tokens += res.input_tokens + res.output_tokens
            draft_cost += res.cost_usd or 0.0
            candidate, draft_problems = parse_output(res.content)
            if candidate is not None and candidate.plan and candidate.openapi_spec:
                draft_out = candidate
                break
            # Re-ask with parse errors only; keep the previous reply as short JSON context.
            draft_messages = [*draft_messages[:2],
                              {"role": "assistant", "content": _THINK.sub("", res.content)[-12000:]},
                              {"role": "user", "content": "The draft reply could not be parsed:\n- "
                               + "\n- ".join(draft_problems[:15]) + "\nReturn the corrected, complete JSON object."}]

        if draft_out is None:
            raise PlannerFailed(draft_problems, draft_attempts)

        # Apply deterministic repairs to the draft, then check if it is already fully valid.
        # If so, skip the refine pass entirely (single model call path).
        self.fixes = normalize_output(draft_out)
        draft_validation = check_output(draft_out)
        if not draft_validation:
            return _build_artifacts(draft_out, draft_models, draft_tokens, draft_cost, draft_attempts, problems=[])

        # ------------------------------------------------------------------ pass 2: refine
        refine_user = (
            f"User request:\n{request}\n\n"
            f"DRAFT contract and plan:\n"
            f"plan: {json.dumps(draft_out.plan.model_dump(), default=str)[:2000]}\n"
            f"openapi_spec: {json.dumps(draft_out.openapi_spec, default=str)[:4000]}\n"
            f"unresolved assumptions: {json.dumps([a.model_dump() for a in draft_out.plan.assumption_register], default=str)[:2000]}\n\n"
            "This is the REFINE pass. Resolve as many unresolved assumptions as possible using reasonable "
            "defaults. Produce the FINAL validated OpenAPI 3.1 contract and plan. Keep only truly "
            "unresolvable items in plan.assumption_register. Reply with ONE JSON object only."
        )
        if existing_contract:
            refine_user += ("\n\nExisting contract (keep its endpoints unless the request changes them):\n"
                            + existing_contract)

        refine_messages = [
            {"role": "system", "content": REFINE_SYSTEM},
            {"role": "user", "content": refine_user},
        ]

        out: PlannerOutput | None = None
        problems: list[str] = []
        models: list[str] = list(draft_models)
        tokens, cost = draft_tokens, draft_cost
        refine_attempts = 0
        for refine_attempts in range(1, self.max_attempts + 1):
            # Downselected to Slot B (Nemotron-3-Super) for routine contract refinement.
            # Router escalates to Slot A (Ultra) on repeated validation failures via
            # escalate_to_premium_after_failures (default 2 attempts).
            res = await self.router.call("planner", refine_messages, task_type="plan",
                                         failed_attempts=refine_attempts - 1, stage_id=stage_id,
                                         preferred_slot=Slot.B)
            models.append(res.model_id)
            tokens += res.input_tokens + res.output_tokens
            cost += res.cost_usd or 0.0
            candidate, problems = parse_output(res.content)
            if candidate is not None:
                out = candidate
                self.fixes = normalize_output(candidate)
                problems = check_output(candidate)
            if not problems:
                break
            # Re-ask with the validator's findings only.
            refine_messages = [*refine_messages[:2],
                               {"role": "assistant", "content": _THINK.sub("", res.content)[-12000:]},
                               {"role": "user", "content": "The validator rejected your refined reply:\n- "
                                + "\n- ".join(problems[:15]) + "\nReturn the corrected, complete JSON object."}]

        total_attempts = draft_attempts + refine_attempts

        if out is None:
            # Refine failed: if the draft itself validates, use it as-is rather than discarding all work.
            draft_fixes = normalize_output(draft_out)
            draft_problems = check_output(draft_out)
            if not draft_problems:
                out = draft_out
                problems = []
                self.fixes = draft_fixes
                models = list(draft_models)
                tokens, cost = draft_tokens, draft_cost
                total_attempts = draft_attempts
            else:
                raise PlannerFailed(problems, total_attempts)

        return _build_artifacts(out, models, tokens, cost, total_attempts, problems=problems)

    # ---------------------------------------------------------- single-pass (original behaviour)
    async def _plan_single_pass(self, request: str, stage_id: str,
                                existing_contract: str | None = None) -> PlannerArtifacts:
        """Original single-pass planner: generate, validate, re-ask on failure. Unchanged behaviour."""
        user = f"User request:\n{request}"
        if existing_contract:
            user += ("\n\nThis is a FOLLOW-UP. Current contract (keep its endpoints unless the request changes them):\n"
                     f"{existing_contract}")
        messages = [{"role": "system", "content": compose("planner").text}, {"role": "user", "content": user}]
        problems: list[str] = []
        out: PlannerOutput | None = None
        models: list[str] = []
        tokens, cost = 0, 0.0
        attempt = 0
        for attempt in range(1, self.max_attempts + 1):
            # No schema, so no provider JSON mode: measured 2026-10-30 (5 requests x 2), JSON mode + the injected
            # schema dropped Nemotron 3 Super from 10/10 to 4/10 valid plans (empty openapi_spec paths); Ultra went
            # 9/10 -> 10/10. Plain mode + parse_output + validator re-asks is the better default for Super.
            res = await self.router.call("planner", messages, task_type="api_contract" if existing_contract else "plan",
                                         failed_attempts=attempt - 1, stage_id=stage_id)
            models.append(res.model_id)
            tokens += res.input_tokens + res.output_tokens
            cost += res.cost_usd or 0.0
            candidate, problems = parse_output(res.content)
            if candidate is not None:
                out = candidate
                self.fixes = normalize_output(candidate)
                problems = check_output(candidate)
            if not problems:
                break
            # Re-ask with the validator's findings only; the previous reply is kept as context (it is short JSON).
            messages = [*messages[:2], {"role": "assistant", "content": _THINK.sub("", res.content)[-12000:]},
                        {"role": "user", "content": "The validator rejected your reply:\n- " + "\n- ".join(problems[:15])
                         + "\nReturn the corrected, complete JSON object."}]
        if out is None:
            raise PlannerFailed(problems, attempt)
        return _build_artifacts(out, models, tokens, cost, attempt, problems=problems)


class PlannerFailed(Exception):
    def __init__(self, problems: list[str], attempts: int):
        super().__init__(f"Planner produced no parseable plan after {attempts} attempts: {'; '.join(problems)[:300]}")
        self.problems = problems


def write_artifacts(root, a: PlannerArtifacts, contract_path: str = "contract/openapi.yaml") -> None:
    """plan.json, types.ts and task_assignments.json at the workspace root (ai1-planner layout); the contract as YAML.

    The merged contract/openapi.yaml remains the single canonical artifact consumed by the Backend and
    Frontend agents. In addition, contract modules (security, schemas, per-resource paths) are written
    alongside it for human review and targeted override. Module files never replace the merged root.
    """
    (root / contract_path).parent.mkdir(parents=True, exist_ok=True)
    (root / contract_path).write_text(a.contract_yaml, encoding="utf-8")

    # Write contract modules alongside the merged root (Change 4.3).
    try:
        spec = yaml.safe_load(a.contract_yaml)
        if isinstance(spec, dict):
            for rel_path, content in split_contract_into_modules(spec).items():
                module_path = root / rel_path
                module_path.parent.mkdir(parents=True, exist_ok=True)
                module_path.write_text(content, encoding="utf-8")
    except yaml.YAMLError:
        # If the contract YAML cannot be parsed, skip module emission; the merged root is still valid output.
        pass

    (root / "plan.json").write_text(json.dumps({**a.plan.model_dump(), "parallel_groups": a.parallel_groups},
                                               indent=2, ensure_ascii=False), encoding="utf-8")
    (root / "types.ts").write_text(a.types_ts, encoding="utf-8")
    (root / "task_assignments.json").write_text(json.dumps(a.task_assignments, indent=2, ensure_ascii=False),
                                                encoding="utf-8")


def tasks_brief(a: PlannerArtifacts, owner: str) -> str:
    """The plan's tasks for one builder, as instructions (no model call)."""
    lines = []
    for t in a.plan.tasks:
        if t.owner != owner:
            continue
        lines.append(f"- {t.task_id} {t.title}: {t.description}")
        if t.endpoints:
            lines.append(f"  endpoints: {', '.join(t.endpoints)}")
        lines.append("  acceptance: " + "; ".join(t.acceptance_checks))
    return "\n".join(lines)
