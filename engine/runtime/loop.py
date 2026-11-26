"""Autonomous agent runtime: plan, then a tool loop that observes, recovers and verifies.

Model-agnostic by construction: it talks to a ModelAdapter (engine/models) and a Toolbox (execution service).
Nothing here knows which model or server is behind the adapter.

Final status is decided from evidence, never from the model's claim alone:
    completed           finish(status=done) was called AND the verification command exited 0
    done_unverified     finish(status=done) was called and no verification command was available
    failed              finish(status=failed), verification failed, or an unrecoverable error
    blocked             finish(status=blocked) (the model says it needs something it cannot get)
    incomplete          iteration / time / token limit reached, or the model stopped without calling finish
    cancelled           the user cancelled
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from engine.local.exec_client import ExecUnavailable
from engine.models.base import estimate_tokens
from engine.models.types import ModelError, ToolCall
from engine.router.health import ErrorKind

from .tools import SPEC_BY_NAME, Toolbox, summarize_args

Emit = Callable[[str, dict], Any]

SYSTEM = """You are an autonomous software engineering agent working in a project workspace on the user's machine.
You act only through the provided tools; their results are real (real files, real command output).
Work in small verified steps: inspect before you change, run tests or commands to check your work, read error
output carefully and fix the cause. Paths are relative to the workspace root.
When the task is finished call finish with status "done" and a verify_command that proves it when one exists
(for example the test command). If you cannot finish, call finish with status "failed" or "blocked" and say why.
Never claim something works unless a tool result showed it."""


@dataclass
class Limits:
    max_iterations: int = 40
    wall_timeout_s: float = 3600.0
    tool_timeout_s: float = 300.0
    max_reply_tokens: int = 2048
    max_total_tokens: int | None = None
    repeat_failure_limit: int = 3
    max_consecutive_errors: int = 8
    max_text_only_replies: int = 2
    model_retries: int = 3
    approval_wait_s: float = 900.0
    verify_command: str | None = None  # configured by the user; overrides the model's suggestion


@dataclass
class Outcome:
    status: str
    summary: str = ""
    iterations: int = 0
    verification: dict | None = None
    error: dict | None = None
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    plan: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class Cancelled(Exception):
    pass


class AgentRuntime:
    def __init__(self, adapter, toolbox: Toolbox, emit: Emit, limits: Limits | None = None, skills_text: str = "",
                 approval_waiter: Callable[[dict], Awaitable[str]] | None = None, environment: str = "",
                 system_prompt: str | None = None):
        # Additive hooks (2026-11, general tasks in cloud mode): a toolbox may bring its own `spec_by_name` and an
        # async `verify_finish(args) -> dict | None`; `system_prompt` replaces the coding-agent prompt. Local mode
        # passes none of these and behaves exactly as before.
        self.system_prompt = system_prompt
        self.adapter = adapter
        self.tools = toolbox
        self.emit = emit
        self.limits = limits or Limits()
        self.skills_text = skills_text
        self.environment = environment  # what the execution machine reported (OS, arch, available commands)
        self.approval_waiter = approval_waiter or self._poll_approval
        self.messages: list[dict] = []
        self.plan = ""
        self.usage = {"input_tokens": 0, "output_tokens": 0}
        ctx = getattr(adapter, "context_window", None) or 8192
        # leave room for the reply; observations are capped relative to the context window
        self.ctx = ctx
        self.tools.obs_chars = max(800, min(12000, int(ctx * 3.5 * 0.2)))

    # ---- public ---------------------------------------------------------------------------------------------
    async def run(self, goal: str) -> Outcome:
        t0 = time.monotonic()
        if not self.messages:
            sys = (self.system_prompt or SYSTEM) + (f"\n\nExecution machine: {self.environment}" if self.environment else "") \
                + (f"\n\nSkills (follow when relevant):\n{self.skills_text}" if self.skills_text else "")
            self.messages.append({"role": "system", "content": sys})
        self.messages.append({"role": "user", "content": goal})
        self.emit("goal", {"text": goal})
        try:
            return await asyncio.wait_for(self._run(goal), timeout=self.limits.wall_timeout_s)
        except TimeoutError:
            return self._end(Outcome("incomplete", f"wall-clock limit of {self.limits.wall_timeout_s:.0f}s reached",
                                     error={"kind": "timeout"}), t0)
        except asyncio.CancelledError:
            await self._cancel_running()
            self._end(Outcome("cancelled", "cancelled by the user"), t0)
            raise
        except ExecUnavailable as e:
            return self._end(Outcome("failed", "lost connection to the execution machine",
                                     error={"kind": "exec_unreachable", "detail": str(e)}), t0)

    # ---- loop --------------------------------------------------------------------------------------------------
    async def _run(self, goal: str) -> Outcome:
        t0 = time.monotonic()
        await self._make_plan()
        failures: dict[str, int] = {}
        consecutive_errors = text_only = 0
        it = 0
        while it < self.limits.max_iterations:
            it += 1
            if self.limits.max_total_tokens and sum(self.usage.values()) > self.limits.max_total_tokens:
                return self._end(Outcome("incomplete", "token budget exhausted", it, error={"kind": "token_budget"}), t0)
            self.emit("iteration", {"n": it})
            try:
                res = await self._model_turn(tools=True)
            except ModelError as e:
                return self._end(Outcome("failed", f"model error: {e.detail}", it, error=_err(e)), t0)

            calls = res.tool_calls
            assistant: dict = {"role": "assistant", "content": res.text or ""}
            if calls:
                assistant["tool_calls"] = [c.openai() for c in calls]
            self.messages.append(assistant)
            if res.text.strip():
                self.emit("assistant", {"text": res.text[:4000], "tool_mode": res.tool_mode})

            if not calls:
                parse_err = (res.finish_reason or "").startswith("tool_call_parse_error")
                text_only += 1
                if text_only > self.limits.max_text_only_replies:
                    return self._end(Outcome("incomplete", "the model stopped calling tools without calling finish; "
                                                           f"last reply: {res.text[:300]}", it,
                                             error={"kind": "no_finish"}), t0)
                hint = (f"Your tool call could not be parsed: {res.finish_reason}. Use the exact format."
                        if parse_err else
                        "You replied without calling a tool, so nothing happened. The task is still: "
                        f"{goal[:600]}\nDo the next step now by calling exactly one tool (for example read_file, "
                        "edit_file or run_command). Only if a tool result already proved the task is complete, call "
                        "finish.")
                self.messages.append({"role": "user", "content": hint})
                self.emit("recovery", {"reason": "no_tool_call", "hint": hint})
                continue
            text_only = 0

            for call in calls:
                if call.name == "finish":
                    out = await self._finish(call, it)
                    if out is not None:
                        return self._end(out, t0)
                    continue
                if call.name == "update_plan":
                    self.plan = str(call.arguments.get("plan", ""))[:3000]
                    self.emit("plan", {"plan": self.plan, "revised": True})
                    self._tool_result(call, "plan updated")
                    continue
                outcome = await self._execute(call)
                key = f"{call.name}:{json.dumps(call.arguments, sort_keys=True)}"
                if outcome.ok:
                    consecutive_errors = 0
                    failures.pop(key, None)
                else:
                    consecutive_errors += 1
                    failures[key] = failures.get(key, 0) + 1
                    if failures[key] >= self.limits.repeat_failure_limit:
                        note = (f"The same {call.name} call has now failed {failures[key]} times with the same "
                                "arguments. Do not repeat it: read the error, inspect the files, and change approach.")
                        self.messages.append({"role": "user", "content": note})
                        self.emit("recovery", {"reason": "repeated_failure", "tool": call.name, "count": failures[key]})
                    if consecutive_errors >= self.limits.max_consecutive_errors:
                        return self._end(Outcome("failed", f"{consecutive_errors} tool calls failed in a row; last: "
                                                           f"{outcome.content[:300]}", it,
                                                 error={"kind": "tool_failures"}), t0)
        return self._end(Outcome("incomplete", f"iteration limit ({self.limits.max_iterations}) reached", it,
                                 error={"kind": "iteration_limit"}), t0)

    async def _make_plan(self) -> None:
        if self.plan:
            return
        ask = {"role": "user", "content": "Before acting, write a short numbered plan (at most 6 steps) for this task. "
                                          "Do not call tools yet."}
        try:
            res = await self._model_turn(tools=False, extra=[ask], max_tokens=min(512, self.limits.max_reply_tokens))
        except ModelError as e:
            self.emit("error", {"stage": "plan", **_err(e)})
            raise
        self.plan = res.text.strip()[:3000] or "(no plan returned)"
        self.messages.append({"role": "assistant", "content": f"Plan:\n{self.plan}"})
        self.messages.append({"role": "user", "content": "Now carry out the plan step by step using the tools."})
        self.emit("plan", {"plan": self.plan, "revised": False})

    # ---- model calls with recovery ----------------------------------------------------------------------------
    async def _model_turn(self, tools: bool, extra: list[dict] | None = None, max_tokens: int | None = None):
        max_tokens = max_tokens or self.limits.max_reply_tokens
        specs = self.tools.specs if tools else None
        compacted_for_overflow = False
        attempt = 0
        while True:
            attempt += 1
            msgs = self._fit(extra or [], specs, max_tokens)
            est = estimate_tokens(msgs, specs)
            # The reply gets whatever the context window has left (up to the configured maximum).
            reply = min(max_tokens, self.ctx - est - 64)
            t0 = time.monotonic()
            self.emit("model_call", {"attempt": attempt, "messages": len(msgs), "est_input_tokens": est,
                                     "max_reply_tokens": reply})
            try:
                if reply < 128:
                    raise ModelError(ErrorKind.CONTEXT_LENGTH, f"~{est} input tokens leave no room for a reply in a "
                                                               f"{self.ctx}-token context window")
                res = await self.adapter.chat(msgs, tools=specs, max_tokens=reply, temperature=0.2)
            except ModelError as e:
                self.emit("model_error", {"attempt": attempt, **_err(e), "latency_s": round(time.monotonic() - t0, 2)})
                if e.kind is ErrorKind.CONTEXT_LENGTH and not compacted_for_overflow:
                    compacted_for_overflow = True
                    self._compact(aggressive=True)
                    continue
                if e.kind.transient and attempt < self.limits.model_retries:
                    await asyncio.sleep(min(2 ** attempt, 20))
                    continue
                raise
            u = res.usage
            self.usage["input_tokens"] += u.input_tokens or 0
            self.usage["output_tokens"] += u.output_tokens or 0
            self.emit("model_result", {"latency_s": res.latency_s, "input_tokens": u.input_tokens,
                                       "output_tokens": u.output_tokens, "tool_mode": res.tool_mode,
                                       "tool_calls": [c.name for c in res.tool_calls],
                                       "finish_reason": res.finish_reason})
            return res

    def _input_budget(self, max_tokens: int) -> int:
        """Tokens the prompt may use: the window minus a reply reserve (a quarter of the window, at least 256)."""
        reserve = min(max_tokens, max(256, self.ctx // 4))
        return self.ctx - reserve - 64

    def _fit(self, extra: list[dict], specs, max_tokens: int) -> list[dict]:
        budget = self._input_budget(max_tokens)
        if estimate_tokens(self.messages + extra, specs) > budget:
            self._compact(aggressive=False)
        if estimate_tokens(self.messages + extra, specs) > budget:
            self._compact(aggressive=True, target=budget - estimate_tokens(extra))
        return self.messages + extra

    def _compact(self, aggressive: bool, target: int | None = None) -> None:
        """Shrink history: old tool results become one-line stubs; if still needed, drop the oldest turns
        (keeping system, goal, plan and the most recent exchange intact, and never splitting a tool-call pair)."""
        head = self.messages[:4]  # system, goal, plan, "carry out the plan"
        tail = self.messages[len(head):]
        keep_recent = 2 if aggressive else 6
        shrunk = 0
        for m in tail[:-keep_recent] if len(tail) > keep_recent else []:
            if m["role"] == "tool" and len(m["content"]) > 160:
                m["content"] = m["content"][:150] + " ...[older output removed]"
                shrunk += 1
            elif m["role"] == "assistant" and len(m.get("content") or "") > 300:
                m["content"] = m["content"][:280] + " ...[shortened]"
                shrunk += 1
        dropped = 0
        if aggressive:
            budget = target if target is not None else self._input_budget(self.limits.max_reply_tokens)
            while len(tail) > keep_recent and estimate_tokens(head + tail, self.tools.specs) > budget:
                tail.pop(0)
                dropped += 1
                while tail and tail[0]["role"] == "tool":  # results belong to the dropped assistant turn
                    tail.pop(0)
                    dropped += 1
            while tail and tail[0]["role"] == "tool":
                tail.pop(0)
                dropped += 1
            if dropped:
                tail.insert(0, {"role": "user", "content": f"[{dropped} older messages were removed to fit the "
                                                           f"context window. Current plan:\n{self.plan[:800]}]"})
        self.messages = head + tail
        self.emit("context_compacted", {"shrunk": shrunk, "dropped": dropped, "aggressive": aggressive,
                                        "est_tokens": estimate_tokens(self.messages, self.tools.specs),
                                        "context_window": self.ctx})

    # ---- tools -----------------------------------------------------------------------------------------------
    async def _execute(self, call: ToolCall):
        spec_map = getattr(self.tools, "spec_by_name", None) or SPEC_BY_NAME
        spec = spec_map.get(call.name)
        self.emit("tool_call", {"id": call.id, "name": call.name, "args": summarize_args(call.arguments)})
        t0 = time.monotonic()
        if spec is None:
            from .tools import ToolOutcome
            outcome = ToolOutcome(False, f"unknown tool {call.name!r}. Available: {', '.join(spec_map)}",
                                  error="unknown_tool")
        elif "__invalid_json__" in call.arguments:
            from .tools import ToolOutcome
            outcome = ToolOutcome(False, "arguments were not valid JSON", error="bad_arguments")
        elif (bad := _check_args(spec, call.arguments)) is not None:
            from .tools import ToolOutcome
            outcome = ToolOutcome(False, f"{bad}. Expected arguments for {call.name}: "
                                         f"{json.dumps(spec.parameters.get('properties', {}))}; required: "
                                         f"{spec.parameters.get('required', [])}", error="bad_arguments")
        else:
            outcome = await self.tools.call(call.name, call.arguments)
            if outcome.error == "approval_required" and outcome.approval:
                outcome = await self._with_approval(call, outcome)
        self.emit("tool_result", {"id": call.id, "name": call.name, "ok": outcome.ok, "error": outcome.error,
                                  "duration_s": round(time.monotonic() - t0, 3), "output": outcome.content[:6000],
                                  "data": _trace_data(outcome.data)})
        self._tool_result(call, outcome.content if outcome.ok else f"ERROR ({outcome.error}): {outcome.content}")
        return outcome

    async def _with_approval(self, call: ToolCall, outcome):
        appr = outcome.approval
        self.emit("approval_required", {"tool": call.name, **appr})
        decision = await self.approval_waiter(appr)
        self.emit("approval_decided", {"approval_id": appr.get("id"), "decision": decision})
        if decision == "approved":
            return await self.tools.call(call.name, call.arguments, approval_id=appr["id"])
        from .tools import ToolOutcome
        return ToolOutcome(False, f"the user did not approve this action ({decision}): {appr.get('summary', '')}. "
                                  "Find another way or finish with status blocked.", error="approval_" + decision)

    async def _poll_approval(self, appr: dict) -> str:
        deadline = time.monotonic() + self.limits.approval_wait_s
        while time.monotonic() < deadline:
            a = await self.tools.client.approval(appr["id"])
            if a["status"] in ("approved", "denied", "expired"):
                return a["status"]
            await asyncio.sleep(1.0)
        return "expired"

    def _tool_result(self, call: ToolCall, content: str) -> None:
        self.messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": content})

    async def _finish(self, call: ToolCall, it: int) -> Outcome | None:
        a = call.arguments
        status = a.get("status") if a.get("status") in ("done", "failed", "blocked") else "done"
        summary = str(a.get("summary", ""))[:4000]
        self.emit("finish_called", {"status": status, "summary": summary, "verify_command": a.get("verify_command")})
        if status != "done":
            self._tool_result(call, "acknowledged")
            return Outcome(status, summary, it)
        verify_hook = getattr(self.tools, "verify_finish", None)
        if verify_hook is not None:  # toolbox-defined evidence check (files exist, numbers recomputed, ...)
            verification = await verify_hook(a)
            if verification is None:
                self._tool_result(call, "acknowledged (nothing to verify)")
                return Outcome("done_unverified", summary, it)
            self.emit("verification_finished", verification)
            if verification.get("passed"):
                self._tool_result(call, "verified")
                return Outcome("completed", summary, it, verification=verification)
            self._tool_result(call, f"VERIFICATION FAILED, the task is not done: {verification.get('output', '')}")
            self.emit("recovery", {"reason": "verification_failed"})
            self._last_failed_verification = verification
            return None
        cmd = self.limits.verify_command or (a.get("verify_command") or "").strip() or None
        if not cmd:
            self._tool_result(call, "acknowledged (no verification command)")
            return Outcome("done_unverified", summary, it)
        self.emit("verification_started", {"command": cmd})
        res = await self.tools.call("run_command", {"command": cmd, "timeout_s": int(self.tools.tool_timeout_s)})
        if res.error == "approval_required" and res.approval:
            res = await self._with_approval(ToolCall("verify", "run_command", {"command": cmd}), res)
        verification = {"command": cmd, "passed": res.ok, "exit_code": res.data.get("exit_code"),
                        "output": res.content[-4000:]}
        self.emit("verification_finished", verification)
        if res.ok:
            self._tool_result(call, "verified")
            return Outcome("completed", summary, it, verification=verification)
        # Verification failed: tell the model and keep working (it may still fix it within the limits).
        self._tool_result(call, f"VERIFICATION FAILED, the task is not done. `{cmd}` output:\n{res.content}")
        self.emit("recovery", {"reason": "verification_failed", "command": cmd})
        self._last_failed_verification = verification
        return None

    async def _cancel_running(self) -> None:
        exec_id = getattr(self.tools, "current_exec_id", None)
        try:
            if exec_id:
                await asyncio.shield(self.tools.client.cancel(exec_id))
            await asyncio.shield(self.tools.stop_all_processes())
        except Exception:  # noqa: BLE001 - best effort
            pass

    def _end(self, out: Outcome, t0: float) -> Outcome:
        out.usage = dict(self.usage)
        out.plan = self.plan
        if out.status == "incomplete" and getattr(self, "_last_failed_verification", None):
            out.verification = self._last_failed_verification
            out.status = "failed"
            out.summary = f"verification failed and the agent did not fix it: {out.summary}"
        self.emit("finished", {**out.to_dict(), "duration_s": round(time.monotonic() - t0, 2)})
        return out


def _check_args(spec, args: dict) -> str | None:
    from engine.models.toolcall_fallback import ToolCallParseError, check_arguments
    try:
        check_arguments(spec, args)
    except ToolCallParseError as e:
        return str(e)
    return None


def _err(e: ModelError) -> dict:
    return {"kind": e.kind.value, "detail": e.detail[:500]}


def _trace_data(d: dict) -> dict:
    keep = {}
    for k, v in (d or {}).items():
        if isinstance(v, str) and len(v) > 20000:
            v = v[-20000:]
        keep[k] = v
    return keep
