"""Frontend agent: builds a React + TypeScript (Vite) frontend for the per-run OpenAPI contract.

Same discipline as the Backend agent (engine/agents/backend.py):
read the task -> start from a known-good template (only if no frontend exists) -> regenerate the typed API client
from the contract -> write code -> run its own checks (install, tsc, vite build, contract usage, placeholders,
served-with-backend) -> repair from the real failures -> stop at the iteration/budget limit -> typed BuildResult.

    agent = FrontendAgent(router)
    result = await agent.run(TaskAssignment(stage_id="frontend", agent="frontend", files_allowed=["frontend/**"],
                                            instructions="...", contract_ref="contract/openapi.yaml"), workspace_root)

Ownership: writes only frontend/** within files_allowed. src/api/generated.ts and package.json are AgentForge-owned
(generated from the contract / pinned template) and cannot be changed by the model. Never touches backend/** or
the contract; a contract problem becomes a ContractChangeRequest.
"""

from __future__ import annotations

from engine.prompts import compose

import asyncio
import fnmatch
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Callable

from ..router import ModelRouter, RouterStopped
from ..schemas import BuildResult, CheckResult, ContractChangeRequest, TaskAssignment
from .backend import END_RE, SECTION_RE, START_RE, OwnershipError, _score, parse_output
from .contract import Contract, contract_problems, load_contract
from .frontend_checks import run_frontend_checks
from .frontend_context import GENERATED_PATH, client_summary, generate_client
from .runner import Runner, default_runner

TEMPLATES = Path(__file__).parent / "templates" / "frontend"
MAX_FILE_BYTES = 200_000
PROTECTED = {"frontend/src/api/generated.ts", "frontend/package.json", "frontend/package-lock.json"}
SKIP_DIRS = {"node_modules", "dist", ".vite"}

# Versioned modular prompt (engine/prompts); v1 is the original text. SYSTEM_PROMPT stays for
# backward compatibility; agents compose the active version per call.
SYSTEM_PROMPT = compose("frontend", "v1").text

# 3D / animation feature keywords in the user request or contract: when present, the frontend
# uses prompt version v3 (Three.js + Framer Motion modules) and gets extra iterations.
_3D_KEYWORDS = ("3d", "three.js", "react-three", "webgl", "three-dimensional", "3d scene", "3d model",
                "framer motion", "animation", "animated", "motion", "parallax", "particle")


def _needs_3d_animation(instructions: str, contract) -> bool:
    """Detect if the request asks for 3D or animation features."""
    text = (instructions or "").lower()
    text += " " + (contract.prompt_text() or "").lower()
    return any(k in text for k in _3D_KEYWORDS)


def _truncated_file(text: str) -> str | None:
    """Path of the last file block if the answer ended before its END marker (model hit its output limit)."""
    last = None
    for line in text.splitlines():
        if m := START_RE.match(line):
            last = m.group(1).strip().strip("`")
        elif END_RE.match(line) or SECTION_RE.match(line):
            last = None
    return last


TS_ERROR_RE = re.compile(r"^(src/[\w./-]+\.tsx?)\((\d+),\d+\): error", re.M)


def _error_signatures(checks: list[CheckResult]) -> set[str]:
    """TypeScript errors without line numbers (they shift between attempts), to notice a fix that changed nothing."""
    return {re.sub(r"\(\d+,\d+\)", "", line).strip() for c in checks if not c.passed
            for line in c.log.splitlines() if TS_ERROR_RE.match(line)}


def _error_context(root: Path, failing: list[CheckResult], radius: int = 3, limit: int = 8) -> str:
    """The source lines around each TypeScript error, so the fix stays local instead of becoming a rewrite."""
    seen, parts = set(), []
    for c in failing:
        for path, line in TS_ERROR_RE.findall(c.log):
            if (path, line) in seen or len(seen) >= limit:
                continue
            seen.add((path, line))
            f = root / "frontend" / path
            if not f.is_file():
                continue
            lines, n = f.read_text(encoding="utf-8", errors="replace").splitlines(), int(line)
            snippet = "\n".join(f"{'>' if i + 1 == n else ' '}{i + 1:4} | {lines[i]}"
                                for i in range(max(0, n - 1 - radius), min(len(lines), n + radius)))
            parts.append(f"frontend/{path} line {n}:\n{snippet}")
    return ("\n\n## Source at the errors (> marks the line)\n" + "\n\n".join(parts)) if parts else ""


def _fe_files(root: Path) -> dict[str, str]:
    fe = root / "frontend"
    out = {}
    for p in sorted(fe.rglob("*")) if fe.is_dir() else []:
        rel = p.relative_to(root).as_posix()
        if p.is_file() and not (set(p.relative_to(fe).parts) & SKIP_DIRS):
            out[rel] = p.read_text(encoding="utf-8", errors="replace")
    return out


def _restore(root: Path, files: dict[str, str]) -> None:
    for rel in set(_fe_files(root)) - set(files):
        (root / rel).unlink()
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body, encoding="utf-8", newline="\n")


def product_name(api_title: str | None) -> str:
    """What users see: "Snake Star API" -> "Snake Star" (the contract's title names the API, not the product)."""
    name = re.sub(r"\s*(REST\s+)?(API|Service|Backend|Server)\s*(v?\d+(\.\d+)*)?\s*$", "", (api_title or "").strip(), flags=re.I)
    return name or (api_title or "App").strip() or "App"


class FrontendAgent:
    def __init__(self, router: ModelRouter, runner: Runner | None = None, max_iterations: int = 8,
                 on_progress: Callable[[str, str], None] | None = None):
        self.router = router
        self.runner = runner or default_runner()
        self.max_iterations = max_iterations
        self.on_progress = on_progress  # (phase, message): plan | implement | verify | repair | done | failed

    def _progress(self, phase: str, message: str) -> None:
        if self.on_progress:
            self.on_progress(phase, message)

    async def run(self, task: TaskAssignment, workspace_root: Path) -> BuildResult:
        if task.agent != "frontend":
            raise ValueError(f"FrontendAgent received a task for agent '{task.agent}'")
        if not task.files_allowed or not all(g.startswith("frontend/") for g in task.files_allowed):
            raise ValueError(f"files_allowed must stay under frontend/**, got {task.files_allowed}")
        root = Path(workspace_root)
        result = BuildResult(stage_id=task.stage_id, agent="frontend", status="failed")
        contract_path = Path(task.contract_ref or "contract/openapi.yaml")
        if not contract_path.is_absolute():
            contract_path = root / contract_path
        if not contract_path.is_file():
            result.status = "contract_change_requested"
            result.contract_change = ContractChangeRequest(problem=f"contract not found at {task.contract_ref}",
                                                           proposed_change="the Planner must write contract/openapi.yaml",
                                                           reason="the frontend is generated against the contract")
            return result
        contract = load_contract(contract_path)
        problems = contract_problems(contract)
        if problems:
            result.status = "contract_change_requested"
            result.contract_change = ContractChangeRequest(problem="; ".join(problems), proposed_change="fix the listed problems",
                                                           reason="the per-run contract failed validation")
            result.notes = ["contract rejected by validation: " + "; ".join(problems)]
            return result

        # Detect 3D/animation needs: use prompt v3 and extra iterations.
        use_3d = _needs_3d_animation(task.instructions, contract)
        if use_3d:
            self.max_iterations = max(self.max_iterations, 10)
            result.notes.append("3D/animation features detected: using prompt v3 and extra iterations")

        changed: set[str] = set()
        fe = root / "frontend"
        if not (fe / "package.json").exists():  # preserve an existing frontend; scaffold only an empty one
            self._progress("plan", "Scaffolding the React + TypeScript template")
            for tmpl in TEMPLATES.rglob("*.tmpl"):
                rel = tmpl.relative_to(TEMPLATES).with_suffix("").as_posix()
                rel = ".gitignore" if rel == "gitignore" else rel
                dest = fe / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(tmpl.read_text(encoding="utf-8").replace("{title}", product_name(contract.title)),
                                encoding="utf-8", newline="\n")
                changed.add(f"frontend/{rel}")
        client = generate_client(contract)
        gen = root / GENERATED_PATH
        if not gen.exists() or gen.read_text(encoding="utf-8") != client:
            gen.parent.mkdir(parents=True, exist_ok=True)
            gen.write_text(client, encoding="utf-8", newline="\n")
            changed.add(GENERATED_PATH)
        self._progress("plan", f"Typed API client generated for {len(contract.endpoints)} endpoints")

        failing = [CheckResult(name="reviewer", passed=False, log=t) for t in task.reviewer_failures]
        best: tuple[float, dict[str, str], list[CheckResult]] | None = None
        prev_errors: set[str] = set()
        try:
            for i in range(self.max_iterations):
                result.iterations = i + 1
                self._progress("repair" if failing else "implement",
                               f"Attempt {i + 1}: " + (f"fixing {', '.join(c.name for c in failing)}" if failing else "writing pages and components"))
                res = await self.router.call(
                    "frontend", self._messages(task, contract, root, failing, use_3d),
                    task_type="code_frontend" if not failing else ("debug" if i == 0 else "test_repair"),
                    failed_attempts=task.failed_attempts + i, stage_id=task.stage_id, output_tokens_est=12_000)
                result.tokens += res.input_tokens + res.output_tokens
                if res.cost_usd is None:
                    result.unpriced_calls += 1
                else:
                    result.cost_usd += res.cost_usd
                model = f"{res.slot.value}:{res.model_id}"
                if model not in result.models_used:
                    result.models_used.append(model)
                (root / ".agentforge").mkdir(exist_ok=True)
                (root / ".agentforge" / f"frontend_iter{i + 1}.md").write_text(res.content, encoding="utf-8")

                files, notes, ccr = parse_output(res.content)
                cut = _truncated_file(res.content)
                if cut and cut in files:  # never write half a file: it only produces confusing compiler errors
                    del files[cut]
                if ccr:
                    result.status, result.contract_change = "contract_change_requested", ccr
                    break
                if notes:
                    result.notes.append(notes)
                if cut:
                    log = (f"Your answer stopped in the middle of {cut} (no === END FILE === marker), so that file was "
                           "NOT written. Output fewer files: only the ones that need changes, each complete.")
                    if not files:
                        failing = [CheckResult(name="output truncated", passed=False, log=log)]
                        result.checks = failing
                        continue
                    result.notes.append(f"output truncated: {cut} not written")
                if not files:
                    failing = [CheckResult(name="output format", passed=False, log="No files found. Use the exact === FILE: path === format.")]
                    result.checks = failing
                    continue
                try:
                    for path, content in files.items():
                        changed.add(self._write(root, task, path, content))
                except OwnershipError as e:
                    if best:
                        _restore(root, best[1])
                    failing = [CheckResult(name="file ownership", passed=False, log=str(e))]
                    result.checks = failing
                    continue

                self._progress("verify", "Installing, type-checking, building and checking contract usage")
                checks = await asyncio.to_thread(run_frontend_checks, root, contract, self.runner)
                failing = [c for c in checks if not c.passed]
                (root / ".agentforge" / f"frontend_iter{i + 1}_checks.md").write_text(
                    "\n\n".join(f"## {c.name}: {'not executed' if c.skipped else 'ok' if c.passed else 'FAILED'}\n{c.log}"
                                for c in checks), encoding="utf-8")
                if not failing:
                    result.checks, result.status = checks, "done"
                    break
                score = _score(checks)
                if best is None or score >= best[0]:
                    best = (score, _fe_files(root), checks)
                    result.checks = checks
                else:  # regression guard, as in the Backend agent
                    _restore(root, best[1])
                    result.checks = best[2]
                    failing = [c for c in best[2] if not c.passed] + [CheckResult(
                        name="regression", passed=False,
                        log="Your previous change made more checks fail, so it was reverted. Fix the failures below "
                            "starting from the current files, changing as little as possible.")]
                if cut:
                    failing.append(CheckResult(name="output truncated", passed=False, log=log))
                errors = _error_signatures(checks)
                if repeated := sorted(errors & prev_errors):
                    failing.append(CheckResult(name="repeated errors", passed=False, log=(
                        "These errors are unchanged since your previous attempt, so that fix did not work. Re-read the "
                        "TypeScript rules in the system prompt and try a DIFFERENT fix:\n" + "\n".join(repeated[:8]))))
                prev_errors = errors
        except RouterStopped as e:
            result.status = "stopped"
            result.notes.append(f"router stopped: {e.reason}. {e.detail[:300]}")
        result.files_changed = sorted(changed)
        self._progress("done" if result.ok else "failed",
                       f"{result.status}: " + ", ".join(f"{c.name} {'ok' if c.passed else 'FAILED'}" for c in result.checks))
        return result

    # ---- helpers -----------------------------------------------------------------------------------------
    def _messages(self, task: TaskAssignment, contract: Contract, root: Path, failing: list[CheckResult],
                  use_3d: bool = False) -> list[dict]:
        gen = generate_client(contract)
        types = gen[gen.find("export interface"):gen.find("export const api")] if "export interface" in gen else ""
        current = "\n\n".join(f"=== FILE: {p} ===\n{t}\n=== END FILE ===" for p, t in _fe_files(root).items()
                              if p.startswith("frontend/src/") and not p.endswith("api/generated.ts"))[:70_000]
        user = (f"Task ({task.stage_id}): {task.instructions}\n\nAPI contract:\n{contract.prompt_text()}\n\n"
                f"Generated client (src/api/generated.ts) - operations:\n{client_summary(contract)}\n\n"
                f"Generated types:\n{types[:12_000]}\n\nCurrent frontend source files:\n{current}")
        if failing:
            user += ("\n\nThese checks were EXECUTED and FAILED. Make the SMALLEST change that fixes each one: keep "
                     "everything else in the files exactly as it is (do not restructure or restyle). Output only the "
                     "files you change, each in full.\n\n"
                     + "\n\n".join(f"## {c.name}\n{c.log[-3500:]}" for c in failing)
                     + _error_context(root, failing))
        else:
            user += ("\n\nReplace the starter App.tsx and build the complete frontend: pages, components, navigation, "
                     "forms and data views for every operation above.")
        if use_3d:
            user += ("\n\nThis app uses 3D and/or animation features. Use <ThreeCanvas> from '@/components/ThreeCanvas' "
                     "for WebGL scenes, Box/Sphere/AmbientLight/PointLight from '@/lib/useThreeScene' for 3D content, "
                     "and MotionCard/MotionButton/MotionList/fadeIn/staggerContainer from '@/components/AnimatedElement' "
                     "for Framer Motion animations. Follow the 3D and animation rules in your system prompt.")
        user += ("\n\nDo not explain or plan in prose. Start your reply directly with a line like "
                 "'=== FILE: frontend/src/App.tsx ===' and output only file blocks (and the optional notes).")
        version = "v3" if use_3d else "v1"
        system = compose("frontend", version).text.replace("{product}", product_name(contract.title))
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    @staticmethod
    def _write(root: Path, task: TaskAssignment, rel: str, content: str) -> str:
        p = PurePosixPath(rel.replace("\\", "/").lstrip("/"))
        if ".." in p.parts or not p.parts or p.parts[0] != "frontend":
            raise OwnershipError(f"frontend agent may only write frontend/**, not {rel}")
        if str(p) in PROTECTED:
            raise OwnershipError(f"{p} is generated/locked by AgentForge and cannot be changed (no new dependencies; "
                                 "the API client is generated from the contract)")
        if set(p.parts) & SKIP_DIRS:
            raise OwnershipError(f"{p} is a build/dependency folder")
        if not any(fnmatch.fnmatch(str(p), g) for g in task.files_allowed):
            raise OwnershipError(f"{p} is outside files_allowed {task.files_allowed}")
        if len(content.encode()) > MAX_FILE_BYTES:
            raise OwnershipError(f"{p} is larger than {MAX_FILE_BYTES} bytes")
        if re.search(r"(NEBIUS_API_KEY|sk-[A-Za-z0-9]{20,}|\bv1\.[A-Za-z0-9_-]{40,})", content):
            raise OwnershipError(f"{p} contains what looks like a provider secret; secrets never go in browser code")
        target = root / p
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        return str(p)


def clean_build_dirs(root: Path) -> None:
    """Remove frontend/node_modules and dist (used when copying a workspace)."""
    for d in ("node_modules", "dist"):
        shutil.rmtree(root / "frontend" / d, ignore_errors=True)
