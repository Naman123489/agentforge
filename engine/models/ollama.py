"""Adapter for Ollama's native /api/chat.

The native API is used instead of Ollama's /v1 shim because only it accepts `options.num_ctx`; through /v1 the
server's default context applies and long agent histories are truncated without an error.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator

import httpx

from engine.router.health import ErrorKind

from . import toolcall_fallback as fb
from .base import AdapterBase, json_instruction, to_model_error
from .types import ChatDelta, ChatResult, HealthStatus, ModelError, ToolCall, Usage


class OllamaAdapter(AdapterBase):
    kind = "ollama"

    def _root(self) -> str:
        return self.base_url.removesuffix("/v1")

    def _messages(self, messages: list[dict]) -> list[dict]:
        out = []
        names = {}
        for m in messages:
            if m.get("role") == "assistant" and m.get("tool_calls"):
                calls = []
                for c in m["tool_calls"]:
                    names[c["id"]] = c["function"]["name"]
                    calls.append({"function": {"name": c["function"]["name"],
                                               "arguments": json.loads(c["function"]["arguments"] or "{}")}})
                out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
            elif m.get("role") == "tool":
                out.append({"role": "tool", "content": m.get("content") or "",
                            "tool_name": m.get("name") or names.get(m.get("tool_call_id"), "")})
            else:
                out.append({"role": m["role"], "content": m.get("content") or ""})
        return out

    def _body(self, messages, tools, response_schema, max_tokens, temperature, stream) -> dict:
        prompted = self.use_prompted(tools)
        msgs = fb.to_prompted_messages(messages, tools) if prompted else self._messages(messages)
        body: dict = {"model": self.model, "messages": msgs, "stream": stream}
        options: dict = dict(self.extra_body.get("options", {}))
        if self.context_window:
            options.setdefault("num_ctx", self.context_window)
        if max_tokens:
            options["num_predict"] = max_tokens
        if temperature is not None:
            options["temperature"] = temperature
        if options:
            body["options"] = options
        if tools and not prompted:
            body["tools"] = [t.openai() for t in tools]
        if response_schema is not None:
            if self.json_schema == "yes":
                body["format"] = response_schema
            else:
                body["messages"] = msgs + [{"role": "user", "content": json_instruction(response_schema)}]
        for k, v in self.extra_body.items():
            if k != "options":
                body[k] = v
        return body

    def _result(self, data: dict, tools, latency: float) -> ChatResult:
        msg = data.get("message") or {}
        res = ChatResult(text=msg.get("content") or "", model=data.get("model") or self.model,
                         finish_reason=data.get("done_reason"), latency_s=round(latency, 3),
                         usage=Usage(data.get("prompt_eval_count"), data.get("eval_count"), None),
                         reasoning=msg.get("thinking"))
        if self.use_prompted(tools):
            return self.finish_prompted(res, tools)
        for i, c in enumerate(msg.get("tool_calls") or []):
            f = c.get("function") or {}
            args = f.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"__invalid_json__": args}
            args = fb.unwrap_arguments(args) if isinstance(args, dict) else {"__invalid_json__": str(args)}
            res.tool_calls.append(ToolCall(id=c.get("id") or f"call_{int(time.time()*1000)}_{i}", name=f.get("name", ""),
                                           arguments=args, raw_arguments=json.dumps(args)))
        if res.tool_calls:
            res.tool_mode = "native"
        return self.maybe_text_calls(res, tools)

    async def _post(self, body: dict, timeout_s: float | None) -> dict:
        async with httpx.AsyncClient(timeout=timeout_s or self.timeout_s) as c:
            r = await c.post(f"{self._root()}/api/chat", json=body)
        if r.status_code >= 400:
            raise _http_error(r.status_code, r.text)
        return r.json()

    async def chat(self, messages, *, tools=None, response_schema=None, max_tokens=None, temperature=None,
                   timeout_s=None) -> ChatResult:
        self.check_context(messages, tools, max_tokens)
        for _ in range(2):
            body = self._body(messages, tools, response_schema, max_tokens, temperature, stream=False)
            t0 = time.monotonic()
            try:
                data = await self._post(body, timeout_s)
            except Exception as exc:
                err = to_model_error(exc)
                if tools and not self.use_prompted(tools) and (self.tools_rejected(err) or "does not support tools" in err.detail):
                    self.demote_tools()
                    continue
                raise err from exc
            res = self._result(data, tools, time.monotonic() - t0)
            if self.swallowed_tool_call(res, tools) and not self.use_prompted(tools):
                self.demote_tools()
                continue
            return res
        raise AssertionError("unreachable")

    async def stream(self, messages, *, tools=None, max_tokens=None, temperature=None,
                     timeout_s=None) -> AsyncIterator[ChatDelta]:
        self.check_context(messages, tools, max_tokens)
        body = self._body(messages, tools, None, max_tokens, temperature, stream=True)
        t0 = time.monotonic()
        text: list[str] = []
        final: dict = {}
        calls: list = []
        try:
            async with httpx.AsyncClient(timeout=timeout_s or self.timeout_s) as c:
                async with c.stream("POST", f"{self._root()}/api/chat", json=body) as r:
                    if r.status_code >= 400:
                        raise _http_error(r.status_code, (await r.aread()).decode(errors="replace"))
                    async for line in r.aiter_lines():
                        if not line.strip():
                            continue
                        d = json.loads(line)
                        if d.get("error"):
                            raise _http_error(500, d["error"])
                        m = d.get("message") or {}
                        if m.get("content"):
                            text.append(m["content"])
                            yield ChatDelta(text=m["content"])
                        calls.extend(m.get("tool_calls") or [])
                        if d.get("done"):
                            final = d
        except ModelError:
            raise
        except Exception as exc:
            raise to_model_error(exc) from exc
        final = {**final, "message": {"content": "".join(text), "tool_calls": calls}}
        yield ChatDelta(done=True, result=self._result(final, tools, time.monotonic() - t0))

    async def health(self) -> HealthStatus:
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(f"{self._root()}/api/tags")
            names = [m.get("name") for m in r.json().get("models", [])]
        except Exception as exc:  # noqa: BLE001
            return HealthStatus(False, str(to_model_error(exc)))
        ok = self.model in names
        return HealthStatus(ok, "model installed" if ok else f"model {self.model!r} not installed",
                            round(time.monotonic() - t0, 3))


def _http_error(status: int, text: str) -> ModelError:
    low = text.lower()
    if status == 404:
        return ModelError(ErrorKind.MODEL_NOT_FOUND, text[:300])
    if status in (400, 422):
        if "context" in low and ("length" in low or "exceed" in low):
            return ModelError(ErrorKind.CONTEXT_LENGTH, text[:300])
        return ModelError(ErrorKind.BAD_REQUEST, text[:300])
    if status in (401, 403):
        return ModelError(ErrorKind.AUTH, text[:300])
    if status == 429:
        return ModelError(ErrorKind.RATE_LIMIT, text[:300])
    return ModelError(ErrorKind.SERVER_ERROR, f"HTTP {status}: {text[:300]}")
