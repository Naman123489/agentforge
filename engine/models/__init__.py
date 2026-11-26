"""Universal model adapter: one interface for chat, streaming, tools, structured output, usage, health, errors."""

from __future__ import annotations

from typing import Any

from .ollama import OllamaAdapter
from .openai_compat import OpenAICompatAdapter
from .types import (
    ChatDelta,
    ChatResult,
    HealthStatus,
    ModelAdapter,
    ModelError,
    ToolCall,
    ToolSpec,
    Usage,
)


def make_adapter(server_kind: str, base_url: str, model: str, *, api_key: str | None = None, info: Any = None,
                 timeout_s: float = 600.0, extra_body: dict | None = None):
    """Build the adapter for a discovered model. `info` (engine.local.discovery.ModelInfo) supplies capabilities."""
    kw: dict = {"api_key": api_key, "timeout_s": timeout_s, "extra_body": extra_body}
    if info is not None:
        kw.update(context_window=info.context_window, tool_calling=info.tool_calling.value,
                  json_schema=info.json_schema.value)
    if server_kind == "ollama":
        return OllamaAdapter(base_url, model, **kw)
    url = base_url.rstrip("/")
    return OpenAICompatAdapter(url if url.endswith("/v1") else url + "/v1", model, **kw)


__all__ = ["ChatDelta", "ChatResult", "HealthStatus", "ModelAdapter", "ModelError", "OllamaAdapter",
           "OpenAICompatAdapter", "ToolCall", "ToolSpec", "Usage", "make_adapter"]
