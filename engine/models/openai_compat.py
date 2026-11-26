"""Adapter for OpenAI-compatible chat servers: NVIDIA NIM, vLLM, Nebius Token Factory, LM Studio, llama.cpp."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator

from engine.router.health import ErrorKind

from . import toolcall_fallback as fb
from .base import AdapterBase, json_instruction, to_model_error
from .types import (
    ChatDelta,
    ChatResult,
    HealthStatus,
    ModelError,
    ToolCall,
    ToolSpec,
    Usage,
)


class OpenAICompatAdapter(AdapterBase):
    kind = "openai"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._client = None

    def client(self):
        if self._client is None:
            from openai import AsyncOpenAI
            self._client = AsyncOpenAI(base_url=self.base_url, api_key=self.api_key or "not-needed", max_retries=0)
        return self._client

    def _request(self, messages, tools, response_schema, max_tokens, temperature, stream=False) -> dict:
        prompted = self.use_prompted(tools)
        msgs = fb.to_prompted_messages(messages, tools) if prompted else list(messages)
        req: dict = {"model": self.model, "messages": msgs}
        if tools and not prompted:
            req["tools"] = [t.openai() for t in tools]
        if response_schema is not None:
            if self.json_schema == "yes":
                req["response_format"] = {"type": "json_schema",
                                          "json_schema": {"name": "reply", "schema": response_schema}}
            else:
                req["messages"] = msgs + [{"role": "user", "content": json_instruction(response_schema)}]
        if max_tokens:
            req["max_tokens"] = max_tokens
        if temperature is not None:
            req["temperature"] = temperature
        if self.extra_body:
            req["extra_body"] = self.extra_body
        if stream:
            req["stream"] = True
            req["stream_options"] = {"include_usage": True}
        return req

    async def chat(self, messages, *, tools=None, response_schema=None, max_tokens=None, temperature=None,
                   timeout_s=None) -> ChatResult:
        self.check_context(messages, tools, max_tokens)
        for _ in range(2):  # second pass only after native tools were rejected
            req = self._request(messages, tools, response_schema, max_tokens, temperature)
            t0 = time.monotonic()
            try:
                resp = await asyncio.wait_for(self.client().chat.completions.create(**req),
                                              timeout=timeout_s or self.timeout_s)
            except Exception as exc:
                err = to_model_error(exc)
                if tools and not self.use_prompted(tools) and self.tools_rejected(err):
                    self.demote_tools()
                    continue
                raise err from exc
            res = self._result(resp, tools, time.monotonic() - t0)
            if self.swallowed_tool_call(res, tools) and not self.use_prompted(tools):
                self.demote_tools()
                continue
            return res
        raise AssertionError("unreachable")

    def _result(self, resp, tools: list[ToolSpec] | None, latency: float) -> ChatResult:
        if not resp.choices:
            raise ModelError(ErrorKind.SERVER_ERROR, "server returned no choices")
        ch = resp.choices[0]
        msg = ch.message
        u = getattr(resp, "usage", None)
        details = getattr(u, "completion_tokens_details", None)
        res = ChatResult(text=msg.content or "", model=getattr(resp, "model", self.model) or self.model,
                         finish_reason=ch.finish_reason, latency_s=round(latency, 3),
                         usage=Usage(getattr(u, "prompt_tokens", None), getattr(u, "completion_tokens", None),
                                     getattr(details, "reasoning_tokens", None)),
                         reasoning=getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None))
        if self.use_prompted(tools):
            return self.finish_prompted(res, tools)
        for c in msg.tool_calls or []:
            raw = c.function.arguments or "{}"
            try:
                args = json.loads(raw)
            except json.JSONDecodeError:
                args = {"__invalid_json__": raw}
            res.tool_calls.append(ToolCall(id=c.id or f"call_{len(res.tool_calls)}", name=c.function.name,
                                           arguments=fb.unwrap_arguments(args) if isinstance(args, dict)
                                           else {"__invalid_json__": raw},
                                           raw_arguments=raw))
        if res.tool_calls:
            res.tool_mode = "native"
        return self.maybe_text_calls(res, tools)

    async def stream(self, messages, *, tools=None, max_tokens=None, temperature=None,
                     timeout_s=None) -> AsyncIterator[ChatDelta]:
        self.check_context(messages, tools, max_tokens)
        req = self._request(messages, tools, None, max_tokens, temperature, stream=True)
        t0 = time.monotonic()
        text: list[str] = []
        calls: dict[int, dict] = {}
        usage = Usage()
        finish = None
        deadline = t0 + (timeout_s or self.timeout_s)
        try:
            it = await self.client().chat.completions.create(**req)
            async for chunk in it:
                if time.monotonic() > deadline:
                    raise TimeoutError()
                if chunk.usage:
                    usage = Usage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens, None)
                for ch in chunk.choices or []:
                    d = ch.delta
                    finish = ch.finish_reason or finish
                    if d and d.content:
                        text.append(d.content)
                        yield ChatDelta(text=d.content)
                    for tc in (d.tool_calls or []) if d else []:
                        slot = calls.setdefault(tc.index, {"id": tc.id, "name": "", "args": ""})
                        slot["id"] = tc.id or slot["id"]
                        if tc.function and tc.function.name:
                            slot["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["args"] += tc.function.arguments
        except Exception as exc:
            raise to_model_error(exc) from exc
        res = ChatResult(text="".join(text), usage=usage, finish_reason=finish, model=self.model,
                         latency_s=round(time.monotonic() - t0, 3))
        if self.use_prompted(tools):
            res = self.finish_prompted(res, tools)
        else:
            for i in sorted(calls):
                c = calls[i]
                try:
                    args = json.loads(c["args"] or "{}")
                except json.JSONDecodeError:
                    args = {"__invalid_json__": c["args"]}
                args = fb.unwrap_arguments(args) if isinstance(args, dict) else {"__invalid_json__": c["args"]}
                res.tool_calls.append(ToolCall(id=c["id"] or f"call_{i}", name=c["name"], arguments=args,
                                               raw_arguments=c["args"]))
            res.tool_mode = "native" if res.tool_calls else "none"
            res = self.maybe_text_calls(res, tools)
        yield ChatDelta(done=True, result=res)

    async def health(self) -> HealthStatus:
        t0 = time.monotonic()
        try:
            models = await asyncio.wait_for(self.client().models.list(), timeout=10)
            ids = [m.id for m in models.data]
        except Exception as exc:  # noqa: BLE001
            return HealthStatus(False, str(to_model_error(exc)))
        ok = self.model in ids
        return HealthStatus(ok, "model listed" if ok else f"model {self.model!r} not served (has: {ids[:5]})",
                            round(time.monotonic() - t0, 3))
