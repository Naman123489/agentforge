"""Model-independent types for the universal model adapter (docs/HYBRID_LOCAL_PLAN.md section 3.2)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol

from engine.router.health import ErrorKind

TriState = Literal["yes", "no", "unknown"]
ToolMode = Literal["native", "prompted", "none"]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON schema of the arguments object

    def openai(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters}}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    raw_arguments: str = ""

    def openai(self) -> dict:
        import json
        return {"id": self.id, "type": "function",
                "function": {"name": self.name, "arguments": self.raw_arguments or json.dumps(self.arguments)}}


@dataclass
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None


@dataclass
class ChatResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None
    model: str = ""
    latency_s: float = 0.0
    tool_mode: ToolMode = "none"
    reasoning: str | None = None  # separate reasoning text when the server returns it

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ChatDelta:
    """One streaming chunk. The last chunk has done=True and carries the assembled result."""
    text: str = ""
    done: bool = False
    result: ChatResult | None = None


@dataclass
class HealthStatus:
    ok: bool
    detail: str = ""
    latency_s: float | None = None


class ModelError(Exception):
    """Every adapter failure, classified. The runtime decides retry / compact / stop from `kind`."""

    def __init__(self, kind: ErrorKind, detail: str, retry_after: float | None = None):
        super().__init__(f"{kind.value}: {detail}")
        self.kind = kind
        self.detail = detail
        self.retry_after = retry_after


class ModelAdapter(Protocol):
    model: str
    context_window: int | None

    async def chat(self, messages: list[dict], *, tools: list[ToolSpec] | None = None,
                   response_schema: dict | None = None, max_tokens: int | None = None,
                   temperature: float | None = None, timeout_s: float | None = None) -> ChatResult: ...

    def stream(self, messages: list[dict], *, tools: list[ToolSpec] | None = None,
               max_tokens: int | None = None, temperature: float | None = None,
               timeout_s: float | None = None) -> AsyncIterator[ChatDelta]: ...

    async def health(self) -> HealthStatus: ...

    def describe(self) -> dict[str, Any]: ...
