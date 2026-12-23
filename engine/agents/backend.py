"""Backend agent: implements the API exactly as the OpenAPI contract says, with tests (toolkit section 2).

Loop (same pattern as every agent): read the task -> write code -> run its own checks in the
sandbox -> fix from the real failures -> repeat until the checks pass or the iteration/budget limit
is hit -> return a typed BuildResult. All LLM calls go through the ModelRouter, so a task that keeps
failing escalates from the main coding model (B) to the premium model (A).

    agent = BackendAgent(router)
    result = await agent.run(assignment, workspace_root=Path("runs/42/project"))

Permissions: writes only backend/** (and only the globs in assignment.files_allowed). It never edits
the contract or the frontend; if the contract is wrong it returns a ContractChangeRequest instead.
"""

from __future__ import annotations

from engine.prompts import compose

import asyncio
import fnmatch
import json
import re
from pathlib import Path, PurePosixPath

import yaml

from ..router import ModelRouter, RouterStopped, Slot
from ..schemas import BuildResult, CheckResult, ContractChangeRequest, TaskAssignment
from .backend_checks import run_backend_checks
from .contract import Contract, contract_problems, load_contract
from .runner import Runner, default_runner

MAX_FILE_BYTES = 200_000
TEMPLATES = Path(__file__).parent / "templates" / "backend"

# Versioned modular prompt (engine/prompts); v1 is the original text. SYSTEM_PROMPT stays for
# backward compatibility; agents compose the active version per call.
SYSTEM_PROMPT = compose("backend", "v1").text

FILE_RE = re.compile(r"=== FILE: (.+?) ===\n(.*?)\n=== END FILE ===", re.S)
NOTES_RE = re.compile(r"=== NOTES ===\n(.*?)\n=== END NOTES ===", re.S)
CCR_RE = re.compile(r"=== CONTRACT_CHANGE_REQUEST ===\s*(.*?)=== END ===", re.S)
CCR_KEYS = ("problem", "proposed_change", "reason", "affected_paths")


def parse_ccr(block: str) -> ContractChangeRequest:
    """'key: value' lines (values may continue on following lines) -> contract ContractChangeRequest."""
    fields: dict[str, list[str]] = {}
    key = None
    for line in block.splitlines():
        head = line.split(":", 1)[0].strip().lower()
        if ":" in line and head in CCR_KEYS:
            key = head
            fields[key] = [line.split(":", 1)[1].strip()]
        elif key:
            fields[key].append(line.strip())
    text = {k: " ".join(v).strip() for k, v in fields.items()}
    paths = [x.strip() for x in text.get("affected_paths", "").split(",") if x.strip()]
    return ContractChangeRequest(problem=text.get("problem") or "unspecified contract problem",
                                 proposed_change=text.get("proposed_change") or "see problem",
                                 reason=text.get("reason") or "the backend cannot follow the contract as written",
                                 affected_paths=paths)


class OwnershipError(ValueError):
    pass


def _score(checks: list[CheckResult]) -> float:
    """Higher is better: passing checks dominate, then the share of the agent's own tests that pass."""
    s = 100.0 * sum(c.passed and not c.skipped for c in checks)
    for c in checks:
        if c.name == "pytest":
            nums = {k: int(n) for n, k in re.findall(r"(\d+) (passed|failed|error)", c.log)}
            total = sum(nums.values())
            s += 50.0 * nums.get("passed", 0) / total if total else 0
    return s


def _snapshot_files(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in (root / "backend").rglob("*") if p.is_file() and "__pycache__" not in p.parts
            and p.suffix not in (".db", ".pyc")}


def _restore(root: Path, files: dict[str, str]) -> None:
    for p in list((root / "backend").rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".db", ".pyc") and rel not in files:
            p.unlink()
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body, encoding="utf-8", newline="\n")


START_RE = re.compile(r"^\s*={3,}\s*FILE:\s*(.+?)\s*={3,}\s*$")
END_RE = re.compile(r"^\s*={3,}\s*END(\s+FILE)?\b.*$")
SECTION_RE = re.compile(r"^\s*={3,}\s*(NOTES|CONTRACT_CHANGE_REQUEST)\s*={3,}\s*$")
MD_FILE_RE = re.compile(r"(?:^|\n)[#*`\s]*(backend/[\w./-]+\.py)[`*:\s]*\n```[\w-]*\n(.*?)\n```", re.S)


def _clean(body: str) -> str:
    body = re.sub(r"^\s*```[\w-]*\n", "", body)
    body = re.sub(r"\n```\s*$", "", body.rstrip())
    return body.rstrip() + "\n"


def parse_output(text: str) -> tuple[dict[str, str], str, ContractChangeRequest | None]:
    """Files from the model's answer. Tolerates END markers with a path, a missing END marker
    (truncated answer: the file runs to the next marker or the end), and Markdown-style
    '### backend/app.py' + code fence as a fallback."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    ccr = CCR_RE.search(text)
    files: dict[str, str] = {}
    path, buf = None, []
    for line in text.splitlines():
        m = START_RE.match(line)
        if m or (path and (END_RE.match(line) or SECTION_RE.match(line))):
            if path:
                files[path] = _clean("\n".join(buf))
            path, buf = (m.group(1).strip().strip("`"), []) if m else (None, [])
            continue
        if path:
            buf.append(line)
    if path:
        files[path] = _clean("\n".join(buf))
    if not files:
        files = {p: _clean(b) for p, b in MD_FILE_RE.findall(text)}
    notes = NOTES_RE.search(text)
    return files, (notes.group(1).strip() if notes else ""), \
        (parse_ccr(ccr.group(1)) if ccr else None)


# =====================================================================
# Phase 6.2: Failure Memory
# =====================================================================

class FailureMemory:
    """Persistent failure memory across retries within a run.

    Stores structured failure records so that subsequent model calls can
    learn from what was tried and what went wrong. Stored as JSON in
    <workspace>/.agentforge/failure_memory.json.
    """

    def __init__(self, log_dir: Path):
        self.log_dir = log_dir
        self.path = log_dir / "failure_memory.json"
        self.records: list[dict] = []
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                self.records = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self.records = []

    def save(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.records, indent=2), encoding="utf-8")

    def record(self, iteration: int, checks: list[CheckResult], model: str, files_changed: list[str]) -> None:
        """Record a failed iteration's details."""
        failing = [c for c in checks if not c.passed]
        record = {
            "iteration": iteration,
            "model": model,
            "failing_checks": [
                {"name": c.name, "log": c.log[-2000:] if c.log else ""}
                for c in failing
            ],
            "files_changed": files_changed,
        }
        self.records.append(record)
        self.save()

    def format_for_prompt(self) -> str:
        """Format all recorded failures into a prompt-friendly summary."""
        if not self.records:
            return ""
        lines = ["## Previous failures (learn from these, do not repeat the same mistakes):"]
        for rec in self.records:
            lines.append(f"\n### Iteration {rec['iteration']} (model: {rec['model']})")
            lines.append(f"Files changed: {', '.join(rec['files_changed']) or '(none)'}")
            for fc in rec["failing_checks"]:
                lines.append(f"- Check '{fc['name']}' FAILED:")
                lines.append(f"  {fc['log'][-1500:]}")
        lines.append("\nAvoid repeating the same root causes. If a fix was already tried and failed, try a different approach.")
        return "\n".join(lines)


# =====================================================================
# Phase 6.3: Complexity-Aware Model Selection
# =====================================================================

def analyze_contract_complexity(contract: Contract) -> dict:
    """Analyze an OpenAPI contract and return complexity metrics.

    Returns dict with:
      - endpoint_count: total number of paths
      - table_count: estimated number of database tables
      - has_auth: whether any endpoint requires bearer auth
      - has_foreign_keys: whether relationships between resources exist
      - complexity_score: 0-100 composite score
      - recommended_slot: "A" for complex, "B" for simple
    """
    endpoints = getattr(contract, "endpoints", None) or contract.raw.get("paths", {})
    if isinstance(endpoints, dict):
        endpoint_list = []
        for path, methods in endpoints.items():
            if isinstance(methods, dict):
                for method in methods:
                    endpoint_list.append((method.upper(), path))
    else:
        endpoint_list = [(ep.method.upper(), ep.path) for ep in endpoints]

    endpoint_count = len(endpoint_list)
    auth_endpoints = sum(1 for m, p in endpoint_list if _requires_auth(contract, p))
    unique_resources = len(set(p.rstrip("/").split("/")[-1] for _, p in endpoint_list if p != "/api/health"))

    table_count = max(unique_resources, 1)
    has_auth = auth_endpoints > 0
    has_foreign_keys = table_count > 1 and has_auth

    complexity_score = min(100, int(
        (endpoint_count / 25) * 40 +
        (1 if has_auth else 0) * 20 +
        (table_count / 5) * 20 +
        (1 if has_foreign_keys else 0) * 20
    ))

    recommended_slot = "A" if complexity_score >= 60 else "B"

    return {
        "endpoint_count": endpoint_count,
        "table_count": table_count,
        "has_auth": has_auth,
        "has_foreign_keys": has_foreign_keys,
        "complexity_score": complexity_score,
        "recommended_slot": recommended_slot,
    }


def _requires_auth(contract: Contract, path: str) -> bool:
    """Check if a path requires bearer auth."""
    try:
        raw = contract.raw
        paths = raw.get("paths", {})
        path_methods = paths.get(path, {})
        for method, details in path_methods.items():
            if isinstance(details, dict) and "security" in details:
                return True
        return False
    except Exception:
        return False


# =====================================================================
# Phase 6.5: Template Library
# =====================================================================

TEMPLATE_VARIANTS = {
    "simple_crud": "templates/backend",
    "relational_saas": "templates/backend",
    "multi_tenant": "templates/backend",
}


def select_template_variant(complexity: dict) -> str:
    """Choose template variant based on contract complexity."""
    score = complexity["complexity_score"]
    if score >= 70:
        return "multi_tenant"
    elif score >= 40:
        return "relational_saas"
    else:
        return "simple_crud"


class BackendAgent:
    def __init__(self, router: ModelRouter, runner: Runner | None = None, max_iterations: int = 8):
        self.router = router
        self.runner = runner or default_runner()
        self.max_iterations = max_iterations
        self.failure_memory: FailureMemory | None = None
        self.contract_complexity: dict | None = None

    async def run(self, task: TaskAssignment, workspace_root: Path) -> BuildResult:
        root = Path(workspace_root)
        (root / "backend").mkdir(parents=True, exist_ok=True)
        contract_path = Path(task.contract_ref or "contract/openapi.yaml")
        if not contract_path.is_absolute() and (root / contract_path).exists():
            contract_path = root / contract_path
        contract = load_contract(contract_path)
        problems = contract_problems(contract)
        result = BuildResult(stage_id=task.stage_id, status="failed")
        if problems:
            result.status = "contract_change_requested"
            result.contract_change = ContractChangeRequest(
                problem="; ".join(problems), proposed_change="fix the listed problems in the OpenAPI document",
                reason="the per-run contract failed validation before any code was written")
            result.notes = ["contract rejected by validation: " + "; ".join(problems)]
            return result

        # Phase 6.2: Initialize failure memory
        log_dir = root / ".agentforge"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.failure_memory = FailureMemory(log_dir)

        # Phase 6.3: Analyze contract complexity and select slot/template
        self.contract_complexity = analyze_contract_complexity(contract)
        template_variant = select_template_variant(self.contract_complexity)
        recommended_slot_str = self.contract_complexity["recommended_slot"]
        recommended_slot = Slot.A if recommended_slot_str == "A" else Slot.B
        result.notes.append(
            f"contract complexity: score={self.contract_complexity['complexity_score']}, "
            f"endpoints={self.contract_complexity['endpoint_count']}, "
            f"tables={self.contract_complexity['table_count']}, "
            f"auth={self.contract_complexity['has_auth']}, "
            f"fk={self.contract_complexity['has_foreign_keys']}, "
            f"recommended_slot={recommended_slot_str}, template={template_variant}"
        )

        failing = [CheckResult(name="reviewer", passed=False, log=t) for t in task.reviewer_failures]
        changed: dict[str, str] = {}
        if not (root / "backend" / "main.py").exists():  # toolkit tip: start builders from a known-good skeleton
            for tmpl in sorted(TEMPLATES.glob("**/*.tmpl")):
                rel = f"backend/{tmpl.relative_to(TEMPLATES).with_suffix('')}"
                body = tmpl.read_text(encoding="utf-8").replace("{title}", contract.title or "API")
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(body, encoding="utf-8", newline="\n")
                changed[rel] = "created"
        best: tuple[float, dict[str, str], list[CheckResult]] | None = None  # (score, files, checks)
        try:
            for i in range(self.max_iterations):
                result.iterations = i + 1
                # Phase 6.3: Pass recommended slot to router on first attempt
                res = await self.router.call(
                    "backend", self._messages(task, contract, root, failing),
                    task_type="code_backend" if not failing else ("debug" if i == 0 else "test_repair"),
                    failed_attempts=task.failed_attempts + i, stage_id=task.stage_id,
                    preferred_slot=recommended_slot if i == 0 else None,
                )
                result.tokens += res.input_tokens + res.output_tokens
                if res.cost_usd is None:
                    result.unpriced_calls += 1
                else:
                    result.cost_usd += res.cost_usd
                model = f"{res.slot.value}:{res.model_id}"
                if model not in result.models_used:
                    result.models_used.append(model)

                log_dir = root / ".agentforge"
                log_dir.mkdir(exist_ok=True)
                (log_dir / f"backend_iter{i + 1}.md").write_text(res.content, encoding="utf-8")  # for debugging
                files, notes, ccr = parse_output(res.content)
                if ccr:
                    result.status = "contract_change_requested"
                    result.contract_change = ccr
                    break
                if notes:
                    result.notes.append(notes)
                if not files:
                    failing = [CheckResult(name="output format", passed=False,
                                           log="No files found. Use the exact === FILE: path === format.")]
                    result.checks = failing
                    continue
                try:
                    for path, content in files.items():
                        rel, action = self._write(root, task, path, content)
                        changed.setdefault(rel, action)  # first write decides created vs modified
                except OwnershipError as e:
                    if best:
                        _restore(root, best[1])
                    failing = [CheckResult(name="file ownership", passed=False, log=str(e))]
                    result.checks = failing
                    continue

                checks = await asyncio.to_thread(run_backend_checks, root, contract, self.runner)  # parallel with frontend
                failing = [c for c in checks if not c.passed]
                if not failing:
                    result.checks, result.status = checks, "done"
                    break
                score = _score(checks)
                # Phase 6.2: Record failure in memory
                self.failure_memory.record(i + 1, checks, model, list(changed.keys()))
                if best is None or score >= best[0]:
                    best = (score, _snapshot_files(root), checks)
                    result.checks = checks
                else:
                    # Regression guard: this attempt made things worse. Go back to the best version and say so.
                    _restore(root, best[1])
                    result.checks = best[2]
                    failing = [c for c in best[2] if not c.passed] + [CheckResult(
                        name="regression", passed=False,
                        log="Your previous change made more checks fail (" + ", ".join(c.name for c in checks
                            if not c.passed) + "), so it was reverted. Fix the failures below starting from the "
                        "current files, changing as little as possible.")]
        except RouterStopped as e:
            result.status = "stopped"
            result.notes.append(f"router stopped: {e.reason}. {e.detail[:300]}")
        result.files_changed = sorted(changed)
        return result

    # ---- helpers -------------------------------------------------------------------
    def _messages(self, task: TaskAssignment, contract: Contract, root: Path,
                  failing: list[CheckResult]) -> list[dict]:
        current = self._snapshot(root)
        user = (f"Task ({task.stage_id}): {task.instructions}\n\n"
                f"API contract, summary:\n{contract.prompt_text()}\n\n"
                f"API contract, full OpenAPI document:\n{yaml.safe_dump(contract.raw, sort_keys=False)[:20000]}\n"
                f"Files you may write: {task.files_allowed}\n\nCurrent backend files:\n{current}")
        if failing:
            user += ("\n\nThese checks were EXECUTED against your code and FAILED. Find the root cause and fix it. "
                     "The contract is the referee: if the app disagrees with the contract, fix the app; if a test "
                     "expects something the contract does not say (or tests depend on each other), fix the test. "
                     "Output every file you change in full.\n\n"
                     + "\n\n".join(f"## {c.name}\n{c.log[-3500:]}" for c in failing))
        else:
            user += ("\n\nComplete the starter template: implement every contract endpoint in backend/routers/ and "
                     "tests for each in backend/tests/. Output all files in full.")
        user += ("\n\nDo not explain or plan in prose. Start your reply directly with a line like "
                 "'=== FILE: backend/main.py ===' and output only file blocks (and the optional notes).")

        # Phase 6.2: Append failure memory to prompt
        if self.failure_memory:
            memory_text = self.failure_memory.format_for_prompt()
            if memory_text:
                user += "\n\n" + memory_text

        # Phase 6.3: Append complexity hints
        if self.contract_complexity:
            cx = self.contract_complexity
            user += (
                f"\n\n## Contract complexity hints\n"
                f"- Endpoints: {cx['endpoint_count']} (complexity score: {cx['complexity_score']}/100)\n"
                f"- Estimated tables: {cx['table_count']}\n"
                f"- Auth required: {cx['has_auth']}\n"
                f"- Foreign keys expected: {cx['has_foreign_keys']}\n"
                f"- Recommended model slot: {cx['recommended_slot']}\n"
                f"Use Slot A (premium) for relational/security logic, Slot B (standard) for routine CRUD."
            )

        return [{"role": "system", "content": compose("backend").text}, {"role": "user", "content": user}]

    def _snapshot(self, root: Path, limit: int = 60_000) -> str:
        parts, total = [], 0
        for p in sorted((root / "backend").rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            body = p.read_text(encoding="utf-8", errors="replace")
            total += len(body)
            rel = p.relative_to(root).as_posix()
            parts.append(f"=== FILE: {rel} ===\n{body}\n=== END FILE ===" if total <= limit
                         else f"(omitted {rel}: too long)")
        return "\n\n".join(parts) or "(none yet)"

    @staticmethod
    def _write(root: Path, task: TaskAssignment, rel: str, content: str) -> tuple[str, str]:
        p = PurePosixPath(rel.replace("\\", "/").lstrip("/"))
        if ".." in p.parts or not p.parts or p.parts[0] != "backend":
            raise OwnershipError(f"backend agent may only write backend/**, not {rel}")
        if not any(fnmatch.fnmatch(str(p), g) for g in task.files_allowed):
            raise OwnershipError(f"{p} is outside files_allowed {task.files_allowed}")
        if len(content.encode()) > MAX_FILE_BYTES:
            raise OwnershipError(f"{p} is larger than {MAX_FILE_BYTES} bytes")
        target = root / p
        action = "modified" if target.exists() else "created"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        return str(p), action
