"""Shared adapter behaviour: error classification, context pre-check, tool-mode selection, JSON extraction."""

from __future__ import annotations

import json
import re
from typing import Any

from engine.router.errors import classify_error
from engine.router.health import ErrorKind

from . import toolcall_fallback as fb
from .types import ChatResult, ModelError, ToolSpec, TriState

CHARS_PER_TOKEN = 3.5  # deliberately pessimistic estimate; no tokenizer is assumed for unknown models


def estimate_tokens(messages: list[dict], tools: list[ToolSpec] | None = None) -> int:
    n = sum(len(str(m.get("content") or "")) + len(json.dumps(m.get("tool_calls") or "")) + 8 for m in messages)
    if tools:
        n += sum(len(json.dumps(t.parameters)) + len(t.description) + len(t.name) for t in tools)
    return int(n / CHARS_PER_TOKEN) + 16


def to_model_error(exc: BaseException) -> ModelError:
    if isinstance(exc, ModelError):
        return exc
    kind, retry_after = classify_error(exc)
    msg = str(exc) or type(exc).__name__
    name = type(exc).__name__
    if kind is ErrorKind.SERVER_ERROR and name in ("ConnectError", "RemoteProtocolError", "ReadError"):
        kind = ErrorKind.CONNECTION  # httpx: the server is down or dropped the connection
    elif kind is ErrorKind.SERVER_ERROR and name.endswith("Timeout"):
        kind = ErrorKind.TIMEOUT
    return ModelError(kind, msg[:500], retry_after)


class AdapterBase:
    kind = "base"

    def __init__(self, base_url: str, model: str, *, api_key: str | None = None, context_window: int | None = None,
                 tool_calling: TriState = "unknown", json_schema: TriState = "unknown",
                 timeout_s: float = 300.0, extra_body: dict | None = None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.context_window = context_window
        self.tool_calling = tool_calling
        self.json_schema = json_schema
        self.timeout_s = timeout_s
        self.extra_body = extra_body or {}
        self._prompted_tools = tool_calling == "no"  # flips to True if native tool calls are rejected at runtime

    def describe(self) -> dict[str, Any]:
        return {"kind": self.kind, "base_url": self.base_url, "model": self.model, "context_window": self.context_window,
                "tool_calling": self.tool_calling, "json_schema": self.json_schema,
                "tool_mode": ("prompted" if self._prompted_tools else "native")}

    def check_context(self, messages: list[dict], tools: list[ToolSpec] | None, max_tokens: int | None) -> None:
        """Refuse a request that cannot fit, instead of letting a server truncate it silently (Ollama does)."""
        if not self.context_window:
            return
        need = estimate_tokens(messages, tools) + (max_tokens or 0)
        if need > self.context_window:
            raise ModelError(ErrorKind.CONTEXT_LENGTH,
                             f"request needs ~{need} tokens, model context window is {self.context_window}")

    def use_prompted(self, tools: list[ToolSpec] | None) -> bool:
        return bool(tools) and self._prompted_tools

    def finish_prompted(self, result: ChatResult, tools: list[ToolSpec]) -> ChatResult:
        calls, errors = fb.parse_tool_calls(result.text, tools)
        result.tool_calls = calls
        result.tool_mode = "prompted"
        if errors and not calls:
            result.finish_reason = "tool_call_parse_error: " + "; ".join(errors)[:400]
        return result

    def maybe_text_calls(self, result: ChatResult, tools: list[ToolSpec] | None) -> ChatResult:
        """Native mode but the model wrote tool calls as text (common for small models): parse them."""
        if tools and not result.tool_calls:
            calls, _ = fb.parse_tool_calls(result.text, tools)
            if calls:
                result.tool_calls, result.tool_mode = calls, "prompted"
        return result

    @staticmethod
    def tools_rejected(err: ModelError) -> bool:
        d = err.detail.lower()
        return err.kind is ErrorKind.BAD_REQUEST and any(k in d for k in ("tool", "function"))

    def swallowed_tool_call(self, res: ChatResult, tools: list[ToolSpec] | None) -> bool:
        """Native mode produced tokens but neither text nor a tool call: the server dropped a call it could not parse
        (seen with Ollama 0.40 + nemotron-mini). The caller switches to prompted tool calls and retries."""
        return (bool(tools) and res.tool_mode != "prompted" and not res.tool_calls and not res.text.strip()
                and (res.usage.output_tokens or 0) > 0)

    def demote_tools(self) -> None:
        self._prompted_tools = True


def json_instruction(schema: dict) -> str:
    return ("Reply with only a JSON object (no prose, no code fence) that matches this JSON schema:\n"
            + json.dumps(schema, separators=(",", ":")))


def extract_json(text: str) -> Any:
    """Parse the JSON object in a reply (bare, fenced, or embedded after prose). Raises ModelError."""
    t = (text or "").strip()
    m = re.search(r"```(?:json)?\s*\n(.*?)```", t, re.DOTALL)
    if m:
        t = m.group(1).strip()
    for candidate in (t, t[t.find("{"):t.rfind("}") + 1] if "{" in t else ""):
        if not candidate:
            continue
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    raise ModelError(ErrorKind.INVALID_OUTPUT, f"reply is not valid JSON: {text[:200]!r}")
