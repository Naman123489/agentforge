"""ModelAdapter over the ModelRouter, so the shared agent runtime (engine/runtime/loop.py) runs on Nebius Token Factory
with the router's budgets, health tracking, fallback and the banned-model guard. No local inference is involved."""

from __future__ import annotations

import json
import time
from typing import Any

from engine.models.types import ChatResult, ModelError, ToolCall, ToolSpec, Usage
from engine.router import RouterStopped
from engine.router.errors import classify_error
from engine.router.health import ErrorKind


class RouterAdapter:
    kind = "router"

    def __init__(self, router, role: str = "general", task_type: str = "general_task", stage_id: str | None = None,
                 context_window: int | None = None):
        self.router, self.role, self.task_type, self.stage_id = router, role, task_type, stage_id
        from engine.router.task import TASK_DEFAULTS, TaskType
        slot = TASK_DEFAULTS[TaskType(task_type)][0]
        self.model = router.cfg.slot(slot).model_id
        # Keep the agent's working context well under the model's window: cost and latency grow with it.
        self.context_window = context_window or min(65536, router.cfg.slot(slot).context_window)

    def describe(self) -> dict[str, Any]:
        return {"kind": self.kind, "model": self.model, "context_window": self.context_window, "tool_mode": "native"}

    async def chat(self, messages: list[dict], *, tools: list[ToolSpec] | None = None, response_schema: dict | None = None,
                   max_tokens: int | None = None, temperature: float | None = None,
                   timeout_s: float | None = None) -> ChatResult:
        t0 = time.monotonic()
        try:
            res = await self.router.call(self.role, messages, task_type=self.task_type, max_tokens=max_tokens,
                                         tools=[t.openai() for t in tools] if tools else None, stage_id=self.stage_id)
        except RouterStopped as e:
            kind = ErrorKind.PAYMENT if "budget" in e.reason else ErrorKind.BAD_REQUEST
            raise ModelError(kind, f"model router stopped: {e.reason}: {e.detail[:300]}") from None
        except Exception as e:  # noqa: BLE001
            kind, retry_after = classify_error(e)
            raise ModelError(kind, str(e)[:500], retry_after) from None
        calls = []
        for c in res.tool_calls:
            try:
                args = json.loads(c["arguments"] or "{}")
                if not isinstance(args, dict):
                    args = {"__invalid_json__": True}
            except ValueError:
                args = {"__invalid_json__": True}
            calls.append(ToolCall(id=c["id"], name=c["name"], arguments=args, raw_arguments=c["arguments"] or ""))
        text = res.content or ""
        if "</think>" in text:
            text = text.split("</think>", 1)[1].strip()
        return ChatResult(text=text, tool_calls=calls, usage=Usage(res.input_tokens, res.output_tokens),
                          model=res.model_id, latency_s=round(time.monotonic() - t0, 3),
                          tool_mode="native" if calls else "none", finish_reason="tool_calls" if calls else "stop")

    async def health(self):
        from engine.models.types import HealthStatus
        return HealthStatus(ok=True, detail="routed through the model router")
